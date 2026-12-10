import { useEffect, useMemo, useState } from 'react';
import { errorMessage } from '../../api/client.ts';
import { useSavePlatformAccounts } from '../../api/platforms.ts';
import type { PlatformDetail } from '../../api/types.ts';
import { AccountStatusBadge, Badge } from '../../components/Badge.tsx';
import { Button } from '../../components/Button.tsx';
import { Card, CardBody, CardHead } from '../../components/Card.tsx';
import { plural } from '../../lib/format.ts';
import { useNotify } from '../../lib/notify.ts';

/** The connection's accounts and which ones the AI may use. The plan's limit counts every platform. */
export function AccountsCard({ p }: { p: PlatformDetail }) {
  const save = useSavePlatformAccounts(p.key);
  const notify = useNotify();
  const savedIds = useMemo(() => p.accounts.filter((a) => a.enabled).map((a) => a.id), [p.accounts]);
  const [chosen, setChosen] = useState<Set<string>>(() => new Set(savedIds));
  const [q, setQ] = useState('');
  useEffect(() => setChosen(new Set(savedIds)), [savedIds]);

  const word = p.accountWord;
  const elsewhere = p.plan.enabled - savedIds.length;
  const room = p.plan.accounts - elsewhere;
  const over = chosen.size > room;
  const dirty = chosen.size !== savedIds.length || savedIds.some((id) => !chosen.has(id));
  const needle = q.trim().toLowerCase();
  const rows = p.accounts.filter((a) => !needle || `${a.name} ${a.id}`.toLowerCase().includes(needle));

  const toggle = (id: string) =>
    setChosen((s) => {
      const next = new Set(s);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  const onSave = () =>
    save.mutate([...chosen], {
      onSuccess: (d) => notify.ok(d.message ?? 'Saved'),
      onError: (e) => notify.err(errorMessage(e)),
    });

  return (
    <Card>
      <CardHead
        title={`${word[0]?.toUpperCase()}${word.slice(1)}s`}
        icon="shield"
        right={
          <Badge tone={over ? 'danger' : undefined}>
            {chosen.size} of {p.accounts.length} enabled
          </Badge>
        }
      />
      <CardBody>
        <p className="small muted">
          The AI can only reach the {word}s you enable here. Your {p.plan.name} plan allows {p.plan.accounts}{' '}
          {plural(p.plan.accounts, 'account')} across all platforms
          {elsewhere > 0 ? `; ${elsewhere} ${plural(elsewhere, 'is', 'are')} enabled on other platforms` : ''}.
        </p>
        {p.accounts.length > 8 && (
          <input
            className="input mt-12"
            type="search"
            placeholder={`Search ${word}s`}
            aria-label={`Search ${word}s`}
            value={q}
            onChange={(e) => setQ(e.target.value)}
          />
        )}
        <ul className="account-list">
          {rows.map((a) => (
            <li key={a.id}>
              <label className="account-item">
                <input type="checkbox" checked={chosen.has(a.id)} onChange={() => toggle(a.id)} />
                <span className="account-name">
                  <b>{a.name}</b>
                  <span className="small faint">
                    {a.id}
                    {a.business ? ` · ${a.business}` : ''}
                    {a.currency ? ` · ${a.currency}` : ''}
                  </span>
                </span>
                {a.status && <AccountStatusBadge status={a.status} />}
              </label>
            </li>
          ))}
        </ul>
        {!p.accounts.length && <div className="empty">No {word}s found. Refresh after you get access in {p.name}.</div>}
        {over && (
          <div className="note">
            That is more than your plan allows. Turn {chosen.size - room} off here or on another platform, or upgrade.
          </div>
        )}
        {p.accounts.length > 0 && (
          <div className="actions mt-12">
            <Button size="sm" disabled={!dirty || over || save.isPending} onClick={onSave}>
              {save.isPending ? 'Saving…' : 'Save'}
            </Button>
            <Button variant="ghost" size="sm" onClick={() => setChosen(new Set(p.accounts.map((a) => a.id).slice(0, room)))}>
              Enable first {Math.min(room, p.accounts.length)}
            </Button>
            <Button variant="ghost" size="sm" onClick={() => setChosen(new Set())}>
              None
            </Button>
          </div>
        )}
      </CardBody>
    </Card>
  );
}
