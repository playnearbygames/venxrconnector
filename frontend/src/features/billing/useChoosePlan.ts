import { useState } from 'react';
import { useNavigate } from 'react-router';
import { useChangePlan, useCheckout } from '../../api/billing.ts';
import { errorMessage } from '../../api/client.ts';
import { useMeta } from '../../api/public.ts';
import { withMsg } from '../../lib/notify.ts';
import { type Interval, type PlanId, planName } from '../../lib/plans.ts';

/** Sends the browser to a URL the API returned (Dodo hosted checkout or customer portal). */
export const openExternal = (url: string) => window.location.assign(url);

/**
 * What the pricing buttons do: visitors sign up first; new customers (and every purchase in one-time mode) go
 * to Dodo's hosted checkout; existing subscribers switch plans in place.
 */
export function useChoosePlan({ signedIn, currentPlan }: { signedIn: boolean; currentPlan: PlanId | null }) {
  const { billing, plans } = useMeta();
  const checkout = useCheckout();
  const change = useChangePlan();
  const navigate = useNavigate();
  const [error, setError] = useState<string | null>(null);

  const choose = (plan: PlanId, interval: Interval) => {
    setError(null);
    if (!signedIn) {
      navigate(`/signup?next=${encodeURIComponent(`/pricing?plan=${plan}&interval=${interval}`)}`);
      return;
    }
    if (!billing.ready) {
      setError('Checkout is not configured yet. Please contact support.');
      return;
    }
    const fail = (e: unknown) => setError(errorMessage(e));
    if (billing.oneTime || !currentPlan || currentPlan === 'free') {
      checkout.mutate(
        { plan, interval },
        { onSuccess: (r) => (r.url ? openExternal(r.url) : setError(r.message ?? 'Checkout is not available right now.')), onError: fail },
      );
      return;
    }
    change.mutate(
      { plan, interval },
      {
        onSuccess: (r) => {
          if (r.url) openExternal(r.url);
          else
            navigate(
              withMsg('/dashboard/billing', r.message ?? `Switched to ${planName(plan, plans)}. The change is prorated.`),
            );
        },
        onError: fail,
      },
    );
  };

  return { choose, error, busy: checkout.isPending || change.isPending };
}
