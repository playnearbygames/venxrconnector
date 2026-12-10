import { useEffect, useRef } from 'react';
import { useSearchParams } from 'react-router';
import { useBilling, usePortal, useSyncBilling } from '../../api/billing.ts';
import { errorMessage } from '../../api/client.ts';
import { useMeta } from '../../api/public.ts';
import type { BillingInfo, Subscription } from '../../api/types.ts';
import { Button, ButtonLink } from '../../components/Button.tsx';
import { Card } from '../../components/Card.tsx';
import { Icon } from '../../components/Icon.tsx';
import { PageHead } from '../../components/PageHead.tsx';
import { QueryState } from '../../components/QueryState.tsx';
import { useUser } from '../../app/useUser.ts';
import { fmtDate } from '../../lib/format.ts';
import { useHead } from '../../lib/head.tsx';
import { useNotify } from '../../lib/notify.ts';
import { DeleteAccountCard } from '../account/DeleteAccountCard.tsx';
import { PlanUsageCard } from '../dashboard/SideCards.tsx';
import { openExternal } from './useChoosePlan.ts';

const STATUS_TEXT: Record<string, string> = { active: 'Active', trialing: 'Trial', past_due: 'Payment failed', paused: 'Paused' };

const periodLine = (s: Subscription) =>
  s.currentPeriodEnd ? ` · ${s.cancelAtPeriodEnd ? 'ends' : 'renews'} ${fmtDate(s.currentPeriodEnd)}` : '';

/** Opens Dodo's customer portal (card, invoices, cancel). Comp plans have nothing to manage. */
function usePortalButton(sub: Subscription | null) {
  const portal = usePortal();
  const notify = useNotify();
  const { brand } = useMeta();
  const open = () => {
    if (sub?.comp) {
      notify.ok(`Your plan was granted by the ${brand} team, so there is nothing to manage or pay.`);
      return;
    }
    portal.mutate(undefined, {
      onSuccess: (r) =>
        r.url ? openExternal(r.url) : notify.err(r.message ?? 'No billing portal is available for this subscription yet. Contact support.'),
      onError: (e) => notify.err(errorMessage(e)),
    });
  };
  return { open, busy: portal.isPending };
}

/** The subscription that grants the plan, the one that ended, or the Free plan. */
function PlanCard({ data }: { data: BillingInfo }) {
  const { plans, paymentProcessor } = useMeta();
  const s = data.subscription;
  const ended = data.ended;
  const portal = usePortalButton(s ?? ended);
  if (s)
    return (
      <Card pad>
        <div className="split-row center-y">
          <div>
            <h2 style={{ fontSize: 20 }}>
              {s.planName} · {s.interval === 'year' ? 'yearly' : 'monthly'}
            </h2>
            <p className="muted small mt-4">
              {STATUS_TEXT[s.status] ?? s.status}
              {periodLine(s)}
            </p>
          </div>
          <div className="actions">
            <Button disabled={portal.busy} onClick={portal.open}>
              <Icon name="key" size={14} /> Manage billing
            </Button>
            <ButtonLink variant="ghost" to="/pricing">
              Change plan
            </ButtonLink>
          </div>
        </div>
        <p className="small faint mt-14">
          {s.oneTime
            ? 'Paid once: this plan does not renew. Buy it again on the pricing page to extend it. Receipts are in the'
            : 'Update your card, download invoices, or cancel in the'}{' '}
          {paymentProcessor} billing portal. {paymentProcessor} is our Merchant of Record and appears on your statement.
        </p>
      </Card>
    );
  if (ended)
    return (
      <Card pad>
        <div className="split-row center-y">
          <div>
            <h2 style={{ fontSize: 20 }}>You&apos;re on the Free plan</h2>
            <p className="muted small mt-4">
              Your {ended.planName} subscription ended
              {ended.currentPeriodEnd ? ` on ${fmtDate(ended.currentPeriodEnd)}` : ''}.
            </p>
          </div>
          <div className="actions">
            <ButtonLink to="/pricing">
              <Icon name="bolt" size={14} /> Resubscribe
            </ButtonLink>
            <Button variant="ghost" disabled={portal.busy} onClick={portal.open}>
              Past invoices
            </Button>
          </div>
        </div>
      </Card>
    );
  const free = plans.find((p) => p.id === 'free');
  return (
    <Card pad>
      <h2 style={{ fontSize: 20 }}>You&apos;re on the Free plan</h2>
      <p className="muted" style={{ margin: '6px 0 16px' }}>
        {free?.calls ?? data.plan.calls} tool calls a month and {free?.accounts ?? data.plan.accounts} ad account.
        Upgrade for more calls, more accounts and longer call history.
      </p>
      <ButtonLink to="/pricing">
        <Icon name="bolt" size={14} /> See plans
      </ButtonLink>
    </Card>
  );
}

function Billing({ data }: { data: BillingInfo }) {
  const user = useUser();
  return (
    <div className="dash mt-12">
      <div className="col">
        <PlanCard data={data} />
        <DeleteAccountCard email={user.email} />
      </div>
      <aside className="col">
        <PlanUsageCard
          plan={{ ...data.plan, subscriptionStatus: data.subscription?.status ?? null }}
          used={data.used}
          enabledAccounts={null}
          note="Only billable calls count: refused calls (plan limit, not connected, reconnect needed, invalid arguments, our own error) don't."
        />
      </aside>
    </div>
  );
}

/**
 * Back from Dodo's checkout (?checkout=success): pull the subscription now instead of waiting for the webhook,
 * then show the result as the page message.
 */
function useSyncAfterCheckout() {
  const [params, setParams] = useSearchParams();
  const sync = useSyncBilling();
  const started = useRef(false);
  const back = params.get('checkout') === 'success';
  useEffect(() => {
    if (!back || started.current) return;
    started.current = true;
    const show = (kind: 'msg' | 'err', text: string) =>
      setParams(
        (prev) => {
          const next = new URLSearchParams(prev);
          next.delete('checkout');
          next.delete('msg');
          next.delete('err');
          next.set(kind, text);
          return next;
        },
        { replace: true },
      );
    sync.mutate(undefined, { onSuccess: (r) => show('msg', r.message), onError: (e) => show('err', errorMessage(e)) });
  }, [back, sync, setParams]);
}

/** /dashboard/billing: the plan, this month's billable calls, the billing portal and account deletion. */
export default function BillingPage() {
  const { brand } = useMeta();
  useHead(`Billing · ${brand}`);
  useSyncAfterCheckout();
  const billing = useBilling();
  return (
    <div className="container pb-40">
      <PageHead title="Billing" sub="Your plan, invoices and account." />
      <QueryState query={billing}>{(d) => <Billing data={d} />}</QueryState>
    </div>
  );
}
