import type { ReactNode } from 'react';
import type { UseQueryResult } from '@tanstack/react-query';
import { Link, useNavigate, useSearchParams } from 'react-router';
import { errorMessage } from '../../api/client.ts';
import type { CallFilters, CallList, CallStats } from '../../api/types.ts';
import { Badge, StatusBadge } from '../../components/Badge.tsx';
import { Button, ButtonLink } from '../../components/Button.tsx';
import { Card, CardHead } from '../../components/Card.tsx';
import { EmptyRow } from '../../components/EmptyState.tsx';
import { Flash } from '../../components/Flash.tsx';
import { Stat } from '../../components/PageHead.tsx';
import { Pager } from '../../components/Pager.tsx';
import { Loading } from '../../components/QueryState.tsx';
import { fmtDateTime, num, timeAgo, whoCalled } from '../../lib/format.ts';
import { PlatformOptions, usePlatformNames, useUrlFilters } from './filters.tsx';

/**
 * The call log shared by /dashboard/activity (the user's calls) and /admin/calls (everyone's): stats, URL filters,
 * the table with paging and the top tools. `admin` adds the User column and searches by email too.
 */

const FILTERS = ['q', 'platform', 'status', 'tool'] as const;

export const NOT_BILLED_NOTE =
  'Refused calls (plan limit, not connected, reconnect needed, invalid arguments, our own error) are not billed.';

/** The page's filters and page number, read from the URL. */
export function useCallFilters() {
  const [params] = useSearchParams();
  const url = useUrlFilters(FILTERS);
  const page = Math.max(1, Number(params.get('page')) || 1);
  const query: CallFilters = { ...url.filters, page };
  return { ...url, query };
}

/** "not billed" next to a call's status when it does not count against the plan. */
export function NotBilledBadge({ billable }: { billable: boolean }) {
  if (billable) return null;
  return (
    <>
      {' '}
      <Badge plain title={NOT_BILLED_NOTE}>
        not billed
      </Badge>
    </>
  );
}

function Stats({ s, days }: { s: CallStats; days: number }) {
  const rate = s.total ? `${Math.round(((s.total - s.errors - s.blocked) / s.total) * 100)}%` : '—';
  return (
    <div className="stats" style={{ gridTemplateColumns: 'repeat(auto-fit,minmax(150px,1fr))', margin: '14px 0' }}>
      <Stat value={num(s.total)} label={`Calls (${days}d)`} />
      <Stat value={num(s.last24)} label="Last 24 hours" />
      <Stat value={rate} label="Success rate" />
      <Stat value={num(s.blocked)} label="Blocked by limits" />
      <Stat
        value={
          <>
            {s.p50 ?? '—'}
            <span className="small muted"> / {s.p95 ?? '—'} ms</span>
          </>
        }
        label="Median / p95 duration"
      />
    </div>
  );
}

function Rows({ d, base, admin, empty }: { d: CallList; base: string; admin: boolean; empty: ReactNode }) {
  const navigate = useNavigate();
  return (
    <tbody>
      {d.rows.length ? (
        d.rows.map((r) => (
          <tr key={r.id} className="clickable" onClick={() => navigate(`${base}/${r.id}`)}>
            <td className="small" title={fmtDateTime(r.createdAt)}>
              {timeAgo(r.createdAt)}
            </td>
            {admin && <td className="small">{r.userEmail ?? '—'}</td>}
            <td>
              <code>{r.toolName}</code>
              {r.errorMessage && (
                <div
                  className="small faint"
                  style={{ maxWidth: 420, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}
                >
                  {r.errorMessage}
                </div>
              )}
            </td>
            <td>
              <StatusBadge status={r.status} />
              <NotBilledBadge billable={r.billable} />
            </td>
            <td className="mono small muted hide-sm">{r.accountId ?? '—'}</td>
            <td className="small muted hide-sm">{whoCalled(r)}</td>
            <td className="small muted">{r.durationMs ?? '—'} ms</td>
            <td className="small muted hide-sm">{r.upstreamCount || '—'}</td>
          </tr>
        ))
      ) : (
        <EmptyRow cols={admin ? 8 : 7}>{empty}</EmptyRow>
      )}
    </tbody>
  );
}

interface CallLogProps {
  /** /dashboard/activity or /admin/calls: rows open `${base}/:id`. */
  base: string;
  admin?: boolean;
  calls: UseQueryResult<CallList>;
  filters: ReturnType<typeof useCallFilters>;
  /** How many days the stats cover (defaults to the list's retention). */
  statsDays?: number;
  /** Shown in the table when nothing matches. */
  empty?: ReactNode;
}

/** Stats, the filter bar, the table with its pager and the top tools. */
export function CallLog({ base, admin = false, calls, filters: f, statsDays, empty = 'No calls match.' }: CallLogProps) {
  const { all } = usePlatformNames();
  const d = calls.data;
  const href = (p: number) => {
    const u = new URLSearchParams();
    for (const [k, v] of Object.entries({ ...f.filters, page: p })) if (v) u.set(k, String(v));
    return `${base}?${u}`;
  };
  return (
    <>
      {d && <Stats s={d.stats} days={statsDays ?? d.retentionDays} />}
      <Card>
        <div className="card-head">
          <form className="filters" key={`${f.formKey}|${all.length}`} onSubmit={f.onSubmit}>
            <input
              className="input"
              name="q"
              placeholder={`Search tool, error, account${admin ? ', email' : ''}`}
              aria-label="Search"
              defaultValue={f.filters.q ?? ''}
            />
            <select className="input" name="platform" aria-label="Platform" defaultValue={f.filters.platform ?? ''}>
              <option value="">All platforms</option>
              <PlatformOptions all={all} />
            </select>
            <select className="input" name="status" aria-label="Status" defaultValue={f.filters.status ?? ''}>
              <option value="">Any status</option>
              <option value="success">Success</option>
              <option value="error">Error</option>
              <option value="blocked">Blocked</option>
            </select>
            <select className="input" name="tool" aria-label="Tool" defaultValue={f.filters.tool ?? ''}>
              <option value="">All tools</option>
              {f.filters.tool && !d?.tools.includes(f.filters.tool) && (
                <option value={f.filters.tool}>{f.filters.tool}</option>
              )}
              {(d?.tools ?? []).map((t) => (
                <option key={t} value={t}>
                  {t}
                </option>
              ))}
            </select>
            <Button type="submit" size="sm">
              Filter
            </Button>
            {f.active && (
              <ButtonLink variant="ghost" size="sm" to={base}>
                Clear
              </ButtonLink>
            )}
          </form>
          {d && <span className="small muted">{num(d.total)} calls</span>}
        </div>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>When</th>
                {admin && <th>User</th>}
                <th>Tool</th>
                <th>Status</th>
                <th className="hide-sm">Account</th>
                <th className="hide-sm">Client</th>
                <th>Time</th>
                <th className="hide-sm">API calls</th>
              </tr>
            </thead>
            {d && <Rows d={d} base={base} admin={admin} empty={empty} />}
          </table>
        </div>
        {!d && (calls.isError ? <Flash kind="err">{errorMessage(calls.error)}</Flash> : <Loading />)}
        {d && <Pager page={d.page} pages={d.pages} href={href} />}
      </Card>
      {d && d.stats.topTools.length > 0 && (
        <Card className="mt-16">
          <CardHead title="Top tools" />
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Tool</th>
                  <th>Calls</th>
                  <th>Errors</th>
                  <th>Avg time</th>
                </tr>
              </thead>
              <tbody>
                {d.stats.topTools.map((t) => (
                  <tr key={t.toolName}>
                    <td>
                      <Link to={`${base}?tool=${encodeURIComponent(t.toolName)}`}>
                        <code>{t.toolName}</code>
                      </Link>
                    </td>
                    <td>{t.calls}</td>
                    <td>{t.errors}</td>
                    <td className="small muted">{t.avgMs ?? '—'} ms</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}
    </>
  );
}
