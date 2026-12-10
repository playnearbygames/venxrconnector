import { useAdminBilling } from '../../api/admin.ts';
import { useMeta } from '../../api/public.ts';
import type { AdminBilling } from '../../api/types.ts';
import { Badge } from '../../components/Badge.tsx';
import { Card, CardHead } from '../../components/Card.tsx';
import { EmptyRow } from '../../components/EmptyState.tsx';
import { QueryState } from '../../components/QueryState.tsx';
import { fmtDate, num, timeAgo, usd } from '../../lib/format.ts';
import { PAID_PLAN_IDS } from '../../lib/plans.ts';
import { AdminShell } from './AdminShell.tsx';
import { Kpi, PlanBadge, UserLink, usePlanName } from './shared.tsx';

function Billing({ d }: { d: AdminBilling }) {
  const plan = usePlanName();
  const pastDue = d.subs.filter((s) => s.status === 'past_due').length;
  // Paid plans first, then any other plan the API reports revenue for.
  const planIds = [...PAID_PLAN_IDS, ...d.byPlan.map((p) => p.plan).filter((p) => !(PAID_PLAN_IDS as string[]).includes(p))];
  return (
    <>
      <div className="kpis small-kpis">
        <Kpi label="MRR" value={usd(d.mrr)} hint={`ARR ${usd(d.mrr * 12)}`} />
        <Kpi label="Active subscriptions" value={num(d.live)} hint={`${num(d.comped)} free (comp) plans, not in MRR`} />
        <Kpi label="New (30d)" value={num(d.churn.new30)} />
        <Kpi label="Cancelled (30d)" value={num(d.churn.canceled30)} warn={d.churn.canceled30 > 0} />
        <Kpi label="Payment failed" value={num(pastDue)} warn={pastDue > 0} />
      </div>
      <div className="admin-grid">
        <Card>
          <CardHead title="Revenue by plan" />
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Plan</th>
                  <th>Subscriptions</th>
                  <th>MRR</th>
                </tr>
              </thead>
              <tbody>
                {planIds.map((p) => {
                  const row = d.byPlan.find((x) => x.plan === p);
                  return (
                    <tr key={p}>
                      <td>{plan(p)}</td>
                      <td className="tnum">{num(row?.subs ?? 0)}</td>
                      <td className="tnum">{usd(row?.mrr ?? 0)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </Card>
        <Card>
          <CardHead title="Webhook events" right={<span className="small faint">latest {d.events.length}</span>} />
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Event</th>
                  <th>User</th>
                  <th>Result</th>
                  <th>When</th>
                </tr>
              </thead>
              <tbody>
                {d.events.length ? (
                  d.events.map((e, i) => (
                    <tr key={e.eventId ?? i}>
                      <td className="mono small">{e.eventType}</td>
                      <td className="small ell">{e.email ?? '—'}</td>
                      <td>
                        {e.error ? (
                          <Badge tone="danger" title={e.error}>
                            failed
                          </Badge>
                        ) : e.processed ? (
                          <Badge tone="ok">ok</Badge>
                        ) : (
                          <Badge plain>stored</Badge>
                        )}
                      </td>
                      <td className="small muted">{timeAgo(e.receivedAt)}</td>
                    </tr>
                  ))
                ) : (
                  <EmptyRow cols={4}>No webhooks received yet</EmptyRow>
                )}
              </tbody>
            </table>
          </div>
        </Card>
      </div>
      <Card>
        <CardHead title="Subscriptions" />
        <div className="table-wrap">
          <table className="admin-table">
            <thead>
              <tr>
                <th>User</th>
                <th>Plan</th>
                <th>Interval</th>
                <th>Status</th>
                <th>Period ends</th>
                <th>Subscription ID</th>
                <th>Started</th>
              </tr>
            </thead>
            <tbody>
              {d.subs.length ? (
                d.subs.map((s) => (
                  <tr key={`${s.provider}:${s.providerSubscriptionId}`}>
                    <td className="ell">
                      <UserLink id={s.userId} email={s.email} />
                    </td>
                    <td>
                      <PlanBadge plan={s.plan} status={s.status} />
                    </td>
                    <td className="small">{s.billingInterval === 'year' ? 'Yearly' : 'Monthly'}</td>
                    <td className="small">
                      {s.provider === 'manual' && (
                        <>
                          <Badge plain>free</Badge>{' '}
                        </>
                      )}
                      {s.status}
                      {s.cancelAtPeriodEnd && s.status !== 'canceled' ? ' · cancels at period end' : ''}
                    </td>
                    <td className="small muted">{fmtDate(s.currentPeriodEnd)}</td>
                    <td className="mono small muted">{s.providerSubscriptionId}</td>
                    <td className="small muted">{fmtDate(s.createdAt)}</td>
                  </tr>
                ))
              ) : (
                <EmptyRow cols={7}>No subscriptions yet</EmptyRow>
              )}
            </tbody>
          </table>
        </div>
      </Card>
    </>
  );
}

/** /admin/billing: MRR, subscriptions, churn and billing webhooks. */
export default function AdminBillingPage() {
  const { paymentProcessor } = useMeta();
  const billing = useAdminBilling();
  return (
    <AdminShell title="Billing" sub={`Subscriptions, revenue and ${paymentProcessor || 'billing'} webhooks.`}>
      <QueryState query={billing}>{(d) => <Billing d={d} />}</QueryState>
    </AdminShell>
  );
}
