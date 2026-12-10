import type { ReactNode } from 'react';
import type { UseQueryResult } from '@tanstack/react-query';
import { Link } from 'react-router';
import type { CallDetail } from '../../api/types.ts';
import { StatusBadge } from '../../components/Badge.tsx';
import { Card, CardTitle } from '../../components/Card.tsx';
import { Icon, type IconName } from '../../components/Icon.tsx';
import { QueryState } from '../../components/QueryState.tsx';
import { fmtDateTime, whoCalled } from '../../lib/format.ts';
import { NOT_BILLED_NOTE } from './CallLog.tsx';
import { usePlatformNames } from './filters.tsx';

/** One call's trace (arguments, response, upstream API requests), shared by /dashboard/activity/:id and /admin/calls/:id. */

const pretty = (v: unknown) => JSON.stringify(v, null, 2) ?? 'null';

function Kv({ icon, children }: { icon: IconName; children: ReactNode }) {
  return (
    <div>
      <span className="i">
        <Icon name={icon} size={14} />
      </span>
      <span>{children}</span>
    </div>
  );
}

function Trace({ c, admin }: { c: CallDetail; admin: boolean }) {
  const { name } = usePlatformNames();
  const upstream = c.upstreamCalls ?? [];
  const truncated = Boolean((c.responseBody as { truncated?: boolean } | null)?.truncated);
  return (
    <div className="dash mt-12">
      <div className="col">
        {c.errorMessage && (
          <Card pad>
            <CardTitle>{c.status === 'blocked' ? 'Why it was blocked' : 'Error'}</CardTitle>
            <pre style={{ whiteSpace: 'pre-wrap' }}>{c.errorMessage}</pre>
          </Card>
        )}
        <Card pad>
          <CardTitle>Arguments</CardTitle>
          <pre className="json">{pretty(c.arguments)}</pre>
        </Card>
        <Card pad>
          <CardTitle>
            Response{' '}
            <span className="small faint">
              {c.responseBytes ? `${(c.responseBytes / 1024).toFixed(1)} KB` : ''}
              {truncated ? ' · truncated' : ''}
            </span>
          </CardTitle>
          <pre className="json">{pretty(c.responseBody)}</pre>
        </Card>
        <Card pad>
          <CardTitle>Upstream API calls ({upstream.length})</CardTitle>
          {upstream.length ? (
            <div className="upstream">
              {upstream.map((u, i) => (
                <div className="u" key={i}>
                  <span className="faint">#{i + 1}</span> <span className="m">{u.method ?? ''}</span>
                  <span className="mono">{u.url ?? ''}</span>
                  {u.params !== undefined && u.params !== null && <pre className="json mt-8">{pretty(u.params)}</pre>}
                </div>
              ))}
            </div>
          ) : (
            <p className="small muted">No platform API requests were recorded for this call.</p>
          )}
        </Card>
      </div>
      <aside className="col">
        <Card pad>
          <div className="kv">
            {admin && (
              <Kv icon="key">
                User: <b>{c.userEmail ?? '—'}</b>
              </Kv>
            )}
            <Kv icon="plug">
              Platform: <b>{c.platform ? name(c.platform) : '—'}</b>
            </Kv>
            <Kv icon="megaphone">
              Ad account: <b className="mono">{c.accountId ?? '—'}</b>
            </Kv>
            <Kv icon="chat">
              Client: <b>{whoCalled(c)}</b> via {c.authKind === 'oauth' ? 'OAuth' : 'private link'}
            </Kv>
            <Kv icon="bolt">
              Duration: <b>{c.durationMs ?? '—'} ms</b>
            </Kv>
            <Kv icon="chart">
              Billing: <b>{c.billable ? 'counts against the plan' : 'not billed'}</b>
              {!c.billable && <span className="small faint"> · {NOT_BILLED_NOTE}</span>}
            </Kv>
            <Kv icon="search">
              Request ID: <span className="mono small">{c.requestId ?? '—'}</span>
            </Kv>
            {c.clientUserAgent && (
              <Kv icon="link">
                <span className="small muted" style={{ wordBreak: 'break-all' }}>
                  {c.clientUserAgent}
                </span>
              </Kv>
            )}
          </div>
        </Card>
      </aside>
    </div>
  );
}

/** Back link, tool name, time and status, then the trace. */
export function CallTracePage({
  call,
  back,
  backLabel,
  admin = false,
}: {
  call: UseQueryResult<CallDetail>;
  back: string;
  backLabel: string;
  admin?: boolean;
}) {
  const c = call.data;
  return (
    <div className="container pb-40">
      <div className="page-head">
        <div>
          <Link className="small" to={back}>
            <Icon name="arrow" size={12} /> {backLabel}
          </Link>
          {c && (
            <>
              <h1 className="mt-8">
                <code style={{ fontSize: 22 }}>{c.toolName}</code>
              </h1>
              <p className="muted">
                {fmtDateTime(c.createdAt)} · <StatusBadge status={c.status} />
              </p>
            </>
          )}
        </div>
      </div>
      <QueryState query={call}>{(d) => <Trace c={d} admin={admin} />}</QueryState>
    </div>
  );
}
