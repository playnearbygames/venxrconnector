import { Fragment } from 'react';
import { useAdminUsers } from '../../api/admin.ts';
import type { AdminUsers } from '../../api/types.ts';
import { Badge } from '../../components/Badge.tsx';
import { Button, ButtonLink } from '../../components/Button.tsx';
import { Card } from '../../components/Card.tsx';
import { EmptyRow } from '../../components/EmptyState.tsx';
import { QueryState } from '../../components/QueryState.tsx';
import { fmtDate, num, plural, timeAgo } from '../../lib/format.ts';
import { PLAN_IDS } from '../../lib/plans.ts';
import { AdminShell } from './AdminShell.tsx';
import { PlatformOptions, usePlatformNames, useUrlFilters } from '../calls/filters.tsx';
import { Kpi, MiniMeter, PlanBadge, PlatformBadge, UserLink, usePlanName } from './shared.tsx';

const FILTERS = ['q', 'plan', 'platform', 'state', 'sort'] as const;

function UsersTable({ data }: { data: AdminUsers }) {
  return (
    <div className="table-wrap">
      <table className="admin-table">
        <thead>
          <tr>
            <th>User</th>
            <th>Plan</th>
            <th>Platforms</th>
            <th>This month</th>
            <th>All time</th>
            <th>Errors 30d</th>
            <th>Access</th>
            <th>Last active</th>
            <th>Joined</th>
          </tr>
        </thead>
        <tbody>
          {data.rows.length ? (
            data.rows.map((u) => (
              <tr key={u.id}>
                <td className="ell">
                  <UserLink id={u.id} email={u.email} />
                  {u.isSuper ? (
                    <> <Badge tone="ok">super admin</Badge></>
                  ) : u.isAdmin ? (
                    <> <Badge plain>admin</Badge></>
                  ) : null}
                  {u.suspendedAt && <> <Badge tone="danger">suspended</Badge></>}
                </td>
                <td>
                  <PlanBadge plan={u.plan} status={u.comp ? null : u.subStatus} />
                  {u.comp && <> <Badge plain>free</Badge></>}
                </td>
                <td>
                  {u.conns.length ? (
                    u.conns.map((c, i) => (
                      <Fragment key={c.platform}>
                        {i > 0 && <br />}
                        <PlatformBadge platform={c.platform} status={c.status} />{' '}
                        <span className="small faint">{c.accounts} acct</span>
                      </Fragment>
                    ))
                  ) : (
                    <span className="small faint">none</span>
                  )}
                </td>
                <td style={{ minWidth: 120 }}>
                  <span className="tnum">{num(u.callsMonth)}</span> <span className="small faint">/ {num(u.limit)}</span>
                  <MiniMeter pct={u.pct} />
                </td>
                <td className="tnum">{num(u.callsTotal)}</td>
                <td className={u.errors30 ? 'tnum' : 'tnum faint'}>{num(u.errors30)}</td>
                <td className="small">
                  {u.oauthApps > 0 && `${u.oauthApps} OAuth ${plural(u.oauthApps, 'app')}`}
                  {u.oauthApps > 0 && u.linkLastUsed && <br />}
                  {u.linkLastUsed && `link ${timeAgo(u.linkLastUsed)}`}
                  {!u.oauthApps && !u.linkLastUsed && <span className="faint">not set up</span>}
                </td>
                <td className="small muted">{u.lastCall ? timeAgo(u.lastCall) : '—'}</td>
                <td className="small muted">{fmtDate(u.createdAt)}</td>
              </tr>
            ))
          ) : (
            <EmptyRow cols={9}>No users match these filters.</EmptyRow>
          )}
        </tbody>
      </table>
    </div>
  );
}

/** /admin/users: every user with plan, connections and usage; filters live in the URL. */
export default function AdminUsersPage() {
  const { filters, onSubmit, formKey, active } = useUrlFilters(FILTERS);
  const users = useAdminUsers(filters);
  const plan = usePlanName();
  const { all } = usePlatformNames();
  const s = users.data?.summary;
  return (
    <AdminShell title="Users" sub="Who signed up, what they connected, and how much they use.">
      {s && (
        <div className="kpis small-kpis">
          <Kpi label="All users" value={num(s.total)} />
          <Kpi label="Paying" value={num(s.paying)} />
          <Kpi label="Connected a platform" value={num(s.connected)} />
          <Kpi label="Active (30d)" value={num(s.active30)} />
          <Kpi label="Need reconnect" value={num(s.reconnect)} warn={s.reconnect > 0} />
        </div>
      )}
      <Card>
        <div className="card-head">
          <form className="filters" key={`${formKey}|${all.length}`} onSubmit={onSubmit}>
            <input className="input" name="q" placeholder="Search email" defaultValue={filters.q ?? ''} aria-label="Search email" />
            <select className="input" name="plan" aria-label="Plan" defaultValue={filters.plan ?? ''}>
              <option value="">Any plan</option>
              {PLAN_IDS.map((p) => (
                <option key={p} value={p}>
                  {plan(p)}
                </option>
              ))}
            </select>
            <select className="input" name="platform" aria-label="Platform" defaultValue={filters.platform ?? ''}>
              <option value="">Any platform</option>
              <PlatformOptions all={all} label={(n) => `${n} connected`} />
              <option value="none">Nothing connected</option>
            </select>
            <select className="input" name="state" aria-label="State" defaultValue={filters.state ?? ''}>
              <option value="">Any state</option>
              <option value="active">Active in 30 days</option>
              <option value="inactive">Inactive 30+ days</option>
              <option value="near">Near limit (80%+)</option>
              <option value="reconnect">Needs reconnect</option>
              <option value="suspended">Suspended</option>
              <option value="comp">Free (comp) plan</option>
            </select>
            <select className="input" name="sort" aria-label="Sort" defaultValue={filters.sort ?? 'new'}>
              <option value="new">Newest</option>
              <option value="calls">Most calls this month</option>
              <option value="total">Most calls overall</option>
              <option value="last">Recently active</option>
            </select>
            <Button type="submit" size="sm">
              Apply
            </Button>
            {active && (
              <ButtonLink variant="ghost" size="sm" to="/admin/users">
                Clear
              </ButtonLink>
            )}
          </form>
          {users.data && (
            <span className="small muted">
              {num(users.data.matched)} of {num(users.data.summary.total)}
            </span>
          )}
        </div>
        <QueryState query={users}>{(d) => <UsersTable data={d} />}</QueryState>
      </Card>
    </AdminShell>
  );
}
