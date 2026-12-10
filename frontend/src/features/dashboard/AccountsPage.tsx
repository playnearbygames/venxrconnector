import { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router';
import { errorMessage } from '../../api/client.ts';
import { useAccounts, useSaveAccounts } from '../../api/dashboard.ts';
import { usePlatforms } from '../../api/platforms.ts';
import { useMeta } from '../../api/public.ts';
import type { AccountRow, AccountsResponse } from '../../api/types.ts';
import { AccountStatusBadge, Badge } from '../../components/Badge.tsx';
import { Button } from '../../components/Button.tsx';
import { Card, CardBody, CardHead } from '../../components/Card.tsx';
import { PageHead } from '../../components/PageHead.tsx';
import { QueryState } from '../../components/QueryState.tsx';
import { platformName, plural } from '../../lib/format.ts';
import { useHead } from '../../lib/head.tsx';
import { useNotify } from '../../lib/notify.ts';

/** Rows keep their platform so the same id on two platforms stays two choices. */
const rowKey = (r: Pick<AccountRow, 'platform' | 'id'>) => `${r.platform}:${r.id}`;

function Accounts({ data }: { data: AccountsResponse }) {
  const save = useSaveAccounts();
  const notify = useNotify();
  const platforms = usePlatforms().data?.platforms ?? [];
  const nameOf = (key: string) =>
    data.labels?.[key] ?? platforms.find((p) => p.key === key)?.name ?? platformName(key);
  const pageOf = (key: string) =>
    platforms.some((p) => p.key === key) ? `/dashboard/platforms/${key}` : '/dashboard';

  const saved = useMemo(() => data.rows.filter((r) => r.enabled).map(rowKey), [data.rows]);
  const [chosen, setChosen] = useState<Set<string>>(() => new Set(saved));
  const [q, setQ] = useState('');
  useEffect(() => setChosen(new Set(saved)), [saved]);

  const limit = data.plan.accounts;
  const over = chosen.size > limit;
  const dirty = chosen.size !== saved.length || saved.some((k) => !chosen.has(k));
  const needle = q.trim().toLowerCase();
  const groups = new Map<string, AccountRow[]>();
  for (const r of data.rows) {
    if (needle && !`${r.name} ${r.id} ${nameOf(r.platform)}`.toLowerCase().includes(needle)) continue;
    groups.set(r.platform, [...(groups.get(r.platform) ?? []), r]);
  }

  const toggle = (k: string) =>
    setChosen((s) => {
      const next = new Set(s);
      if (next.has(k)) next.delete(k);
      else next.add(k);
      return next;
    });
  const onSave = () => {
    const ids = data.rows.filter((r) => chosen.has(rowKey(r))).map((r) => r.id);
    save.mutate(ids, { onSuccess: () => notify.ok('Saved'), onError: (e) => notify.err(errorMessage(e)) });
  };

  return (
    <div className="container">
      <PageHead
        title="Accounts"
        sub={`Every account your connections can reach, on every platform. The AI can only use the ones you enable. Your ${data.plan.name} plan allows ${limit} ${plural(limit, 'account')} in all.`}
      />
      {!data.rows.length ? (
        <Card>
          <CardBody>
            <div className="empty">
              No accounts yet. <Link to="/dashboard/platforms">Connect a platform</Link> and its accounts appear here.
            </div>
          </CardBody>
        </Card>
      ) : (
        <>
          <div className="filters mb-16">
            <input
              className="input"
              type="search"
              placeholder="Search accounts"
              aria-label="Search accounts"
              value={q}
              onChange={(e) => setQ(e.target.value)}
            />
            <Badge tone={over ? 'danger' : undefined}>
              {chosen.size} of {limit} enabled
            </Badge>
          </div>
          {[...groups].map(([platform, rows]) => {
            const on = rows.filter((r) => chosen.has(rowKey(r))).length;
            return (
              <Card key={platform} className="mb-16">
                <CardHead
                  title={nameOf(platform)}
                  right={
                    <span className="small faint">
                      {on} of {rows.length} enabled · <Link to={pageOf(platform)}>Open</Link>
                    </span>
                  }
                />
                <CardBody>
                  <ul className="account-list">
                    {rows.map((a) => (
                      <li key={rowKey(a)}>
                        <label className="account-item">
                          <input type="checkbox" checked={chosen.has(rowKey(a))} onChange={() => toggle(rowKey(a))} />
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
                </CardBody>
              </Card>
            );
          })}
          {!groups.size && <div className="empty">No account matches.</div>}
          {over && (
            <div className="note">
              That is {chosen.size - limit} more than your plan allows. Turn some off or{' '}
              <Link to="/pricing">upgrade</Link>.
            </div>
          )}
          <div className="actions mt-12">
            <Button disabled={!dirty || over || save.isPending} onClick={onSave}>
              {save.isPending ? 'Saving…' : 'Save'}
            </Button>
            {dirty && (
              <Button variant="ghost" onClick={() => setChosen(new Set(saved))}>
                Undo changes
              </Button>
            )}
          </div>
        </>
      )}
    </div>
  );
}

/** /dashboard/accounts: one place to choose the AI's accounts across all platforms. */
export default function AccountsPage() {
  const { brand } = useMeta();
  useHead(`Accounts · ${brand}`);
  const accounts = useAccounts();
  return <QueryState query={accounts}>{(d) => <Accounts data={d} />}</QueryState>;
}
