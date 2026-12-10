import { useState } from 'react';
import { Link, useParams } from 'react-router';
import { useMeta } from '../../api/public.ts';
import { usePlatform } from '../../api/platforms.ts';
import type { PlatformDetail } from '../../api/types.ts';
import { Card, CardBody, CardHead, CardTitle } from '../../components/Card.tsx';
import { Icon } from '../../components/Icon.tsx';
import { QueryState } from '../../components/QueryState.tsx';
import { plural, timeAgo } from '../../lib/format.ts';
import { useHead } from '../../lib/head.tsx';
import { AccountsCard } from './AccountsCard.tsx';
import { ConnectForm } from './ConnectForm.tsx';
import { ConnectionActions } from './ConnectionActions.tsx';
import { PlatformLogo } from './PlatformLogo.tsx';
import { PlatformStatus, useUnavailableReason } from './PlatformStatus.tsx';
import { ToolsCard } from './ToolsCard.tsx';

function ConnectionCard({ p }: { p: PlatformDetail }) {
  const [formOpen, setFormOpen] = useState(false);
  const unavailable = useUnavailableReason(p);
  const conn = p.connection;
  const n = conn?.accounts.length ?? 0;
  return (
    <Card>
      <CardHead title="Connection" icon="plug" right={<PlatformStatus p={p} />} />
      <CardBody>
        {conn ? (
          <div className="meta-line">
            <span>
              <b>{n}</b> {plural(n, p.accountWord)}
            </span>
            {conn.accountName && (
              <span>
                Signed in as <b>{conn.accountName}</b>
              </span>
            )}
            <span>Synced {timeAgo(conn.syncedAt)}</span>
            <span>
              <b>{p.callsThisMonth}</b> {plural(p.callsThisMonth, 'call')} this month ({p.plan.callsUsed} of{' '}
              {p.plan.calls} on your plan)
            </span>
          </div>
        ) : (
          <p className="small muted">
            {p.configured
              ? p.connect === 'oauth'
                ? `Sign in to ${p.name} and allow access. You come straight back here.`
                : `${p.name} has no sign-in for outside apps, so you connect it with ${
                    p.connect === 'shopify' ? "your store's own app" : `an ${p.tokenLabel}`
                  }.`
              : unavailable}
          </p>
        )}
        {conn && conn.status !== 'active' && (
          <div className="note">
            <Icon name="alert" size={14} /> {conn.lastError || `${p.name} needs you to connect again.`}
          </div>
        )}
        {formOpen ? (
          <ConnectForm p={p} onDone={() => setFormOpen(false)} />
        ) : (
          <div className="mt-12">
            <ConnectionActions p={p} onOpenForm={() => setFormOpen(true)} />
          </div>
        )}
      </CardBody>
    </Card>
  );
}

function AskCard({ p }: { p: PlatformDetail }) {
  return (
    <Card pad>
      <CardTitle>Try asking</CardTitle>
      <ul className="list small">
        {p.examples.map((e) => (
          <li key={e} className="prompt">
            “{e}”
          </li>
        ))}
      </ul>
    </Card>
  );
}

function WordsCard({ p }: { p: PlatformDetail }) {
  const levels = Object.entries(p.levels);
  if (levels.length < 2) return null;
  return (
    <Card pad>
      <CardTitle>In {p.name}</CardTitle>
      <dl className="levels small">
        {levels.map(([level, word]) => (
          <div key={level}>
            <dt className="faint">{level === 'adset' ? 'ad set' : level}</dt>
            <dd>{word}</dd>
          </div>
        ))}
      </dl>
    </Card>
  );
}

function Page({ p }: { p: PlatformDetail }) {
  return (
    <div className="container">
      <Link className="small muted back-link" to="/dashboard/platforms">
        ← All platforms
      </Link>
      <div className="platform-head">
        <PlatformLogo p={p} size={48} />
        <div>
          <h1>{p.name}</h1>
          <p className="muted">{p.about}</p>
          <span className="small faint">{p.kindTitle}</span>
        </div>
      </div>
      <div className="dash">
        <div className="col">
          <ConnectionCard p={p} />
          {p.connection && <AccountsCard p={p} />}
          <ToolsCard p={p} />
        </div>
        <aside className="col">
          <AskCard p={p} />
          <WordsCard p={p} />
        </aside>
      </div>
    </div>
  );
}

/** /dashboard/platforms/:key: one connector's connection, accounts, tools and questions to try. */
export default function PlatformPage() {
  const { key = '' } = useParams();
  const { brand } = useMeta();
  const platform = usePlatform(key);
  useHead(`${platform.data?.name ?? 'Platform'} · ${brand}`);
  return <QueryState query={platform}>{(p) => <Page p={p} />}</QueryState>;
}
