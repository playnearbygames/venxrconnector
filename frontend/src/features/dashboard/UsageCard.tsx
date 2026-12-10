import type { ConnectorPlatform, UsageSummary } from '../../api/types.ts';
import { StatusBadge } from '../../components/Badge.tsx';
import { Card, CardBody, CardHead } from '../../components/Card.tsx';
import { Bars } from '../../components/Charts.tsx';
import { Empty } from '../../components/EmptyState.tsx';
import { Stat } from '../../components/PageHead.tsx';
import { fmtDate, fmtDateTime, num, platformName, plural, timeAgo, whoCalled } from '../../lib/format.ts';

/** Totals, tool calls per day for the last 14 days and the most recent calls. */
export function UsageCard({ usage, platforms = [] }: { usage: UsageSummary; platforms?: ConnectorPlatform[] }) {
  const nameOf = (key: string) => platforms.find((p) => p.key === key)?.name ?? platformName(key);
  const top = Math.max(1, ...usage.byPlatform.map((p) => p.calls));
  const success = usage.last30 ? `${Math.round(((usage.last30 - usage.errors30) / usage.last30) * 100)}%` : '—';
  return (
    <Card>
      <CardHead title="Usage" icon="chart" right={<span className="small faint">Last 14 days</span>} />
      <CardBody>
        <div className="stats">
          <Stat value={num(usage.total)} label="Tool calls, all time" />
          <Stat value={num(usage.last30)} label="Last 30 days" />
          <Stat value={success} label="Success rate" />
        </div>
        <Bars
          values={usage.daily.map((d) => d.calls)}
          label="Tool calls per day, last 14 days"
          title={(i, v) => `${fmtDate(usage.daily[i]?.day)}: ${v} ${plural(v, 'call')}`}
        />
        <div className="bars-axis">
          <span>{fmtDate(usage.daily[0]?.day)}</span>
          <span>Today</span>
        </div>
        {usage.byPlatform.length > 0 && (
          <div className="mt-24">
            <div className="small faint mb-12">
              This month by platform · {num(usage.thisMonth)} {plural(usage.thisMonth, 'call')} counted toward your plan
            </div>
            {usage.byPlatform.map((p) => (
              <div className="hbar" key={p.platform}>
                <div className="hl">
                  <span>{nameOf(p.platform)}</span>
                  <span className="tnum">{num(p.calls)}</span>
                </div>
                <div className="ht">
                  <div style={{ width: `${(p.calls / top) * 100}%` }} />
                </div>
              </div>
            ))}
          </div>
        )}
        {usage.recent.length ? (
          <div className="table-wrap mt-24">
            <table>
              <thead>
                <tr>
                  <th>When</th>
                  <th>Tool</th>
                  <th>Status</th>
                  <th>Time</th>
                  <th>Client</th>
                </tr>
              </thead>
              <tbody>
                {usage.recent.slice(0, 8).map((r) => (
                  <tr key={r.id}>
                    <td className="small" title={fmtDateTime(r.createdAt)}>
                      {timeAgo(r.createdAt)}
                    </td>
                    <td>
                      <code>{r.toolName}</code>
                    </td>
                    <td>
                      <StatusBadge status={r.status} title={r.errorMessage ?? undefined} />
                    </td>
                    <td className="small muted">{r.durationMs ?? '—'} ms</td>
                    <td className="small muted">{whoCalled(r)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty className="mt-16">
            No requests yet. Add your link to an AI assistant and ask <i>&quot;List my Meta campaigns&quot;</i>.
          </Empty>
        )}
      </CardBody>
    </Card>
  );
}
