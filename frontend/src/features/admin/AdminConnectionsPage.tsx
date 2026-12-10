import { useAdminConnections } from '../../api/admin.ts';
import type { AdminConnections, AdminPlatformConnSummary } from '../../api/types.ts';
import { Button } from '../../components/Button.tsx';
import { Card } from '../../components/Card.tsx';
import { EmptyRow } from '../../components/EmptyState.tsx';
import { QueryState } from '../../components/QueryState.tsx';
import { daysUntil, num, timeAgo } from '../../lib/format.ts';
import { AdminShell } from './AdminShell.tsx';
import { PlatformOptions, usePlatformNames, useUrlFilters } from '../calls/filters.tsx';
import { Kpi, PlatformBadge, UserLink } from './shared.tsx';

const FILTERS = ['platform', 'status'] as const;

function ConnectionsTable({ data }: { data: AdminConnections }) {
  return (
    <div className="table-wrap">
      <table className="admin-table">
        <thead>
          <tr>
            <th>User</th>
            <th>Platform</th>
            <th>Signed in as</th>
            <th>Ad accounts</th>
            <th>Token</th>
            <th>Last error</th>
            <th>Updated</th>
          </tr>
        </thead>
        <tbody>
          {data.rows.length ? (
            data.rows.map((r) => {
              const days = daysUntil(r.tokenExpiresAt);
              return (
                <tr key={r.id}>
                  <td className="ell">
                    <UserLink id={r.userId} email={r.email} />
                  </td>
                  <td>
                    <PlatformBadge platform={r.platform} status={r.status} />
                  </td>
                  <td className="small">{r.externalAccountName ?? '—'}</td>
                  <td className="tnum">
                    {num(r.accounts)}
                    {r.enabled !== null && <span className="small faint"> · {r.enabled} on</span>}
                  </td>
                  <td className={days !== null && days < 7 ? 'small' : 'small muted'}>
                    {days === null ? 'refreshes' : days < 0 ? <b className="text-danger">expired</b> : `${days} days left`}
                  </td>
                  <td className="small faint ell" style={{ maxWidth: 260 }}>
                    {r.lastError ?? ''}
                  </td>
                  <td className="small muted">{timeAgo(r.updatedAt)}</td>
                </tr>
              );
            })
          ) : (
            <EmptyRow cols={7}>No connections</EmptyRow>
          )}
        </tbody>
      </table>
    </div>
  );
}

/** /admin/connections: who is connected to which platform, and which connections need attention. */
export default function AdminConnectionsPage() {
  const { filters, onSubmit, formKey, active } = useUrlFilters(FILTERS);
  const conns = useAdminConnections(filters);
  const { all, name } = usePlatformNames();
  const d = conns.data;
  // One tile per platform the API summarises (over all connections, not just the filtered rows).
  const perPlatform = d
    ? Object.entries(d.summary).filter((e): e is [string, AdminPlatformConnSummary] => typeof e[1] === 'object' && e[1] !== null)
    : [];
  return (
    <AdminShell title="Connections" sub="Which user is connected to which platform, and which connections need attention.">
      {d && (
        <div className="kpis small-kpis">
          {perPlatform.map(([p, s]) => (
            <Kpi key={p} label={`${name(p)} connections`} value={num(s.total)} hint={`${num(s.needsReconnect)} need reconnect`} />
          ))}
          <Kpi
            label="Ad accounts shared"
            value={num(d.rows.reduce((sum, r) => sum + r.accounts, 0))}
            hint={active ? 'across the connections shown' : 'across all connections'}
          />
          <Kpi label="Expiring in 7 days" value={num(d.summary.expiring7)} hint="Meta tokens last ~60 days" />
        </div>
      )}
      <Card>
        <div className="card-head">
          <form className="filters" key={`${formKey}|${all.length}`} onSubmit={onSubmit}>
            <select className="input" name="platform" aria-label="Platform" defaultValue={filters.platform ?? ''}>
              <option value="">All platforms</option>
              <PlatformOptions all={all} />
            </select>
            <select className="input" name="status" aria-label="Status" defaultValue={filters.status ?? ''}>
              <option value="">Any status</option>
              <option value="active">Active</option>
              <option value="needs_reconnect">Needs reconnect</option>
              <option value="expiring">Expiring soon</option>
            </select>
            <Button type="submit" size="sm">
              Apply
            </Button>
          </form>
          {d && <span className="small muted">{num(d.rows.length)} connections</span>}
        </div>
        <QueryState query={conns}>{(data) => <ConnectionsTable data={data} />}</QueryState>
      </Card>
    </AdminShell>
  );
}
