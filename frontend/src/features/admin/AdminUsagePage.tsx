import { Link, useSearchParams } from 'react-router';
import { useAdminUsage } from '../../api/admin.ts';
import type { AdminUsage } from '../../api/types.ts';
import { ButtonLink } from '../../components/Button.tsx';
import { Card, CardBody, CardHead } from '../../components/Card.tsx';
import { Bars } from '../../components/Charts.tsx';
import { EmptyRow } from '../../components/EmptyState.tsx';
import { QueryState } from '../../components/QueryState.tsx';
import { num, pct } from '../../lib/format.ts';
import { AdminShell } from './AdminShell.tsx';
import { usePlatformNames } from '../calls/filters.tsx';
import { HBar, Kpi } from './shared.tsx';

const RANGES = [7, 30, 90];

function Usage({ d }: { d: AdminUsage }) {
  const { name } = usePlatformNames();
  const total = d.statuses.reduce((s, x) => s + x.calls, 0);
  const st = (k: string) => d.statuses.find((x) => x.status === k)?.calls ?? 0;
  const clientMax = Math.max(1, ...d.clients.map((c) => c.calls));
  const platMax = Math.max(1, ...d.platforms.map((p) => p.calls));
  const hours = Array.from({ length: 24 }, (_, h) => d.hours.find((x) => x.hour === h)?.calls ?? 0);
  return (
    <>
      <div className="kpis small-kpis">
        <Kpi label="Calls" value={num(total)} />
        <Kpi label="Success" value={pct(st('success'), total)} />
        <Kpi label="Errors" value={num(st('error'))} />
        <Kpi label="Blocked by limits" value={num(st('blocked'))} />
      </div>
      <div className="admin-grid three">
        <Card>
          <CardHead title="By platform" />
          <CardBody>
            {d.platforms.length ? (
              d.platforms.map((p) => (
                <HBar
                  key={p.platform}
                  label={name(p.platform)}
                  value={p.calls}
                  max={platMax}
                  extra={<span className="faint"> · {p.users} users</span>}
                />
              ))
            ) : (
              <p className="small muted">No calls.</p>
            )}
          </CardBody>
        </Card>
        <Card>
          <CardHead title="By AI client" />
          <CardBody>
            {d.clients.length ? (
              d.clients.slice(0, 8).map((c) => (
                <HBar
                  key={c.client}
                  label={c.client}
                  value={c.calls}
                  max={clientMax}
                  extra={<span className="faint"> · {pct(c.oauth, c.calls)} OAuth</span>}
                />
              ))
            ) : (
              <p className="small muted">No calls.</p>
            )}
          </CardBody>
        </Card>
        <Card>
          <CardHead title="By hour (UTC)" />
          <CardBody>
            <Bars
              className="hours"
              values={hours}
              minPct={3}
              label="Tool calls by hour of day (UTC)"
              title={(h, v) => `${h}:00 UTC · ${v} calls`}
            />
            <div className="chart-axis">
              <span>00</span>
              <span>06</span>
              <span>12</span>
              <span>18</span>
              <span>23</span>
            </div>
          </CardBody>
        </Card>
      </div>
      <Card>
        <CardHead title="Tools" right={<Link className="small" to="/admin/calls">Browse all calls</Link>} />
        <div className="table-wrap">
          <table className="admin-table">
            <thead>
              <tr>
                <th>Tool</th>
                <th>Platform</th>
                <th>Calls</th>
                <th>Users</th>
                <th>Errors</th>
                <th>Error rate</th>
                <th>Blocked</th>
                <th>Avg ms</th>
                <th>p95 ms</th>
              </tr>
            </thead>
            <tbody>
              {d.tools.length ? (
                d.tools.map((t) => (
                  <tr key={`${t.platform}:${t.toolName}`}>
                    <td className="ell">
                      <Link to={`/admin/calls?tool=${encodeURIComponent(t.toolName)}`}>
                        <code>{t.toolName}</code>
                      </Link>
                    </td>
                    <td className="small">{t.platform ? name(t.platform) : '—'}</td>
                    <td className="tnum">{num(t.calls)}</td>
                    <td className="tnum">{num(t.users)}</td>
                    <td className="tnum">{num(t.errors)}</td>
                    <td className={t.errors / Math.max(1, t.calls) > 0.1 ? 'tnum' : 'tnum faint'}>{pct(t.errors, t.calls)}</td>
                    <td className="tnum">{num(t.blocked)}</td>
                    <td className="tnum small muted">{num(t.avgMs)}</td>
                    <td className="tnum small muted">{t.p95 ?? '—'}</td>
                  </tr>
                ))
              ) : (
                <EmptyRow cols={9}>No calls</EmptyRow>
              )}
            </tbody>
          </table>
        </div>
      </Card>
    </>
  );
}

/** /admin/usage?days=7|30|90: tool calls by tool, platform, AI client and hour. */
export default function AdminUsagePage() {
  const [params] = useSearchParams();
  const asked = Number(params.get('days'));
  const days = RANGES.includes(asked) ? asked : 30;
  const usage = useAdminUsage(days);
  return (
    <AdminShell title="Usage" sub="Tool calls by tool, platform, AI client and hour.">
      <div className="filters mb-12">
        {RANGES.map((x) => (
          <ButtonLink key={x} size="sm" variant={x === days ? 'primary' : 'ghost'} to={`/admin/usage?days=${x}`}>
            {x} days
          </ButtonLink>
        ))}
      </div>
      <QueryState query={usage}>{(d) => <Usage d={d} />}</QueryState>
    </AdminShell>
  );
}
