import { Link } from 'react-router';
import { useAdminOverview } from '../../api/admin.ts';
import { useMeta } from '../../api/public.ts';
import type { AdminOverview } from '../../api/types.ts';
import { Card, CardBody, CardHead } from '../../components/Card.tsx';
import { EmptyRow } from '../../components/EmptyState.tsx';
import { QueryState } from '../../components/QueryState.tsx';
import { num, pct, timeAgo, usd } from '../../lib/format.ts';
import { PLAN_IDS } from '../../lib/plans.ts';
import { AdminShell } from './AdminShell.tsx';
import { usePlatformNames } from '../calls/filters.tsx';
import { HBar, Kpi, MiniMeter, StackedBars, UserLink, usePlanName } from './shared.tsx';

const CALL_SERIES = [
  { key: 'success', label: 'Success', cls: 's-ok' },
  { key: 'error', label: 'Error', cls: 's-err' },
  { key: 'blocked', label: 'Blocked', cls: 's-warn' },
] as const;

function Overview({ d }: { d: AdminOverview }) {
  const k = d.kpis;
  const plan = usePlanName();
  const { name } = usePlatformNames();
  // Plans the API counted beyond the four known ones are listed too.
  const planIds = [...PLAN_IDS, ...Object.keys(d.planCounts).filter((p) => !(PLAN_IDS as string[]).includes(p))];
  const planMax = Math.max(1, ...Object.values(d.planCounts).map((v) => v ?? 0));
  const clientMax = Math.max(1, ...d.clients.map((c) => c.calls));
  // The API counts connected users per platform for these keys only; show whatever it returns.
  const connected = (
    [
      ['meta', k.metaUsers],
      ['google', k.googleUsers],
    ] as const
  ).filter(([, v]) => v !== undefined);
  const errorRate = k.errors30 / Math.max(1, k.calls30);
  return (
    <>
      <div className="kpis">
        <Kpi label="Users" value={num(k.users)} hint={`+${num(k.signups7)} this week · +${num(k.signups30)} in 30 days`} />
        <Kpi label="Active users" value={`${num(k.dau)} / ${num(k.wau)} / ${num(k.mau)}`} hint="day / week / month (made a call)" />
        <Kpi
          label="Paying customers"
          value={num(d.paying)}
          hint={`${d.pastDue ? `${d.pastDue} payment failed · ` : `${pct(d.paying, k.users)} of users · `}${num(d.comped)} on a free plan`}
          warn={d.pastDue > 0}
        />
        <Kpi label="MRR" value={usd(d.mrr)} hint={`ARR ${usd(d.mrr * 12)}`} />
        <Kpi label="Calls" value={num(k.callsToday)} hint={`today · ${num(k.calls7)} in 7 days · ${num(k.calls30)} in 30`} />
        <Kpi
          label="Error rate (30d)"
          value={pct(k.errors30, k.calls30)}
          hint={`${num(k.errors30)} errors · ${num(k.blocked30)} blocked`}
          warn={errorRate > 0.05}
        />
        <Kpi
          label="Connected"
          value={connected.map(([p, v]) => `${num(v)} ${name(p)}`).join(' · ')}
          hint={`${num(k.connectedUsers)} users with any platform`}
        />
        <Kpi
          label="Needs attention"
          value={`${num(k.needsReconnect)} · ${num(k.expiring7)}`}
          hint="need reconnect · token expires within 7 days"
          warn={k.needsReconnect > 0}
        />
      </div>

      <div className="admin-grid">
        <Card>
          <CardHead title="Tool calls per day" right={<span className="small faint">30 days · p95 {k.p957 ?? '—'} ms (7d)</span>} />
          <CardBody>
            <StackedBars days={d.series} series={[...CALL_SERIES]} />
          </CardBody>
        </Card>
        <Card>
          <CardHead title="Sign-ups per day" right={<span className="small faint">30 days</span>} />
          <CardBody>
            <StackedBars days={d.signups} series={[{ key: 'n', label: 'Sign-ups', cls: 's-brand' }]} />
          </CardBody>
        </Card>
      </div>

      <div className="admin-grid three">
        <Card>
          <CardHead title="Plans" right={<Link className="small" to="/admin/billing">Billing</Link>} />
          <CardBody>
            {planIds.map((p) => (
              <HBar key={p} label={plan(p)} value={d.planCounts[p] ?? 0} max={planMax} />
            ))}
          </CardBody>
        </Card>
        <Card>
          <CardHead title="AI clients" right={<span className="small faint">30 days</span>} />
          <CardBody>
            {d.clients.length ? (
              d.clients.slice(0, 6).map((c) => (
                <HBar
                  key={c.client}
                  label={c.client}
                  value={c.calls}
                  max={clientMax}
                  extra={<span className="faint"> · {pct(c.oauth, c.calls)} OAuth</span>}
                />
              ))
            ) : (
              <p className="small muted">No calls yet.</p>
            )}
            <p className="small faint mt-8">
              {num(k.oauthUsers)} users connected with OAuth · {num(k.linkUsers)} with a private link
            </p>
          </CardBody>
        </Card>
        <Card>
          <CardHead title="Near their limit" right={<span className="small faint">upgrade prospects</span>} />
          <CardBody>
            {d.nearLimit.length ? (
              d.nearLimit.map((u) => (
                <div className="row-item" key={u.id}>
                  <div className="flex-1">
                    <UserLink id={u.id} email={u.email} />
                    <div className="small faint">
                      {plan(u.plan)} · {num(u.used)} / {num(u.limit)}
                    </div>
                    <MiniMeter pct={u.pct} />
                  </div>
                  <b className="tnum">{u.pct}%</b>
                </div>
              ))
            ) : (
              <p className="small muted">Nobody is above 80% of their plan.</p>
            )}
          </CardBody>
        </Card>
      </div>

      <div className="admin-grid three">
        <Card>
          <CardHead title="Top users" right={<span className="small faint">30 days</span>} />
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>User</th>
                  <th>Calls</th>
                  <th>Errors</th>
                  <th>Last</th>
                </tr>
              </thead>
              <tbody>
                {d.topUsers.length ? (
                  d.topUsers.map((u) => (
                    <tr key={u.id}>
                      <td className="ell">
                        <UserLink id={u.id} email={u.email} />
                      </td>
                      <td className="tnum">{num(u.calls)}</td>
                      <td className="tnum">{num(u.errors)}</td>
                      <td className="small muted">{timeAgo(u.lastCall)}</td>
                    </tr>
                  ))
                ) : (
                  <EmptyRow cols={4}>No calls yet</EmptyRow>
                )}
              </tbody>
            </table>
          </div>
        </Card>
        <Card>
          <CardHead title="Top tools" right={<Link className="small" to="/admin/usage">All usage</Link>} />
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Tool</th>
                  <th>Calls</th>
                  <th>Err</th>
                  <th>p95</th>
                </tr>
              </thead>
              <tbody>
                {d.topTools.length ? (
                  d.topTools.map((t) => (
                    <tr key={t.toolName}>
                      <td className="ell">
                        <code>{t.toolName}</code>
                      </td>
                      <td className="tnum">{num(t.calls)}</td>
                      <td className="tnum">{num(t.errors)}</td>
                      <td className="small muted tnum">{t.p95 ?? '—'}</td>
                    </tr>
                  ))
                ) : (
                  <EmptyRow cols={4}>No calls yet</EmptyRow>
                )}
              </tbody>
            </table>
          </div>
        </Card>
        <Card>
          <CardHead title="Recent errors" right={<Link className="small" to="/admin/calls?status=error">All errors</Link>} />
          <CardBody style={{ paddingTop: 8 }}>
            {d.errors.length ? (
              d.errors.map((e) => (
                <Link className="row-item link-row" key={e.id} to={`/admin/calls/${e.id}`}>
                  <div className="flex-1">
                    <code>{e.toolName}</code>
                    <div className="small faint ell">
                      {e.email ?? '—'} · {e.errorMessage ?? ''}
                    </div>
                  </div>
                  <span className="small faint">{timeAgo(e.createdAt)}</span>
                </Link>
              ))
            ) : (
              <p className="small muted">No errors.</p>
            )}
          </CardBody>
        </Card>
      </div>
    </>
  );
}

/** /admin: KPIs, revenue, 30-day charts, top users and tools, recent errors. */
export default function AdminOverviewPage() {
  const { brand } = useMeta();
  const overview = useAdminOverview();
  return (
    <AdminShell title="Admin" sub={`Everything happening in ${brand}: users, revenue, connections and tool calls.`}>
      <QueryState query={overview}>{(d) => <Overview d={d} />}</QueryState>
    </AdminShell>
  );
}
