import type { ReactNode } from 'react';
import { Link } from 'react-router';
import { useMeta } from '../../api/public.ts';
import { Button, ButtonLink } from '../../components/Button.tsx';
import { Icon } from '../../components/Icon.tsx';
import { usd } from '../../lib/format.ts';
import type { Interval, Plan, PlanId } from '../../lib/plans.ts';

/** Price per month shown on the card: yearly plans show the monthly equivalent. */
const monthlyPrice = (pl: Plan, iv: Interval) => (pl.monthly === 0 ? 0 : iv === 'year' ? Math.round(pl.yearly / 12) : pl.monthly);

function priceNote(pl: Plan, iv: Interval, oneTime: boolean) {
  if (pl.monthly === 0) return 'Free forever';
  if (oneTime) return iv === 'year' ? `${usd(pl.yearly)} once · 12 months, no auto-renewal` : 'Paid once · 1 month, no auto-renewal';
  return iv === 'year' ? `${usd(pl.yearly)} billed yearly` : 'Billed monthly';
}

function PlanCard({ plan, interval, oneTime, cta }: { plan: Plan; interval: Interval; oneTime: boolean; cta: ReactNode }) {
  return (
    <div className={plan.highlight ? 'card plan hl' : 'card plan'}>
      {plan.highlight && <span className="ribbon">Most popular</span>}
      <h3>{plan.name}</h3>
      <p className="tl">{plan.tagline}</p>
      <div className="price">
        <span className="amt">{usd(monthlyPrice(plan, interval))}</span>
        <span className="muted">/ month</span>
      </div>
      <div className="price-note">{priceNote(plan, interval, oneTime)}</div>
      <ul>
        {plan.features.map((f) => (
          <li key={f}>
            <Icon name="check" size={14} />
            <span>{f}</span>
          </li>
        ))}
      </ul>
      {cta}
    </div>
  );
}

/** Landing page version: monthly prices, every button goes to sign-up or the pricing page. */
export function CompactPlanCards() {
  const { plans, billing } = useMeta();
  return (
    <div className="plans">
      {plans.map((pl) => (
        <PlanCard
          key={pl.id}
          plan={pl}
          interval="month"
          oneTime={billing.oneTime}
          cta={
            <ButtonLink variant={pl.highlight ? 'primary' : 'ghost'} block to={pl.id === 'free' ? '/signup' : '/pricing'}>
              {pl.id === 'free' ? 'Start free' : `Choose ${pl.name}`}
            </ButtonLink>
          }
        />
      ))}
    </div>
  );
}

interface PricingCardsProps {
  interval: Interval;
  /** The signed-in user's plan, or null for visitors. */
  currentPlan: PlanId | null;
  signedIn: boolean;
  busy: boolean;
  onChoose: (plan: PlanId) => void;
}

/** Pricing page version: buttons start checkout, switch plans or point to billing. */
export function PricingPlanCards({ interval, currentPlan, signedIn, busy, onChoose }: PricingCardsProps) {
  const { plans, billing } = useMeta();
  const cta = (pl: Plan) => {
    if (currentPlan === pl.id)
      return (
        <ButtonLink variant="ghost" block to="/dashboard/billing">
          Current plan
        </ButtonLink>
      );
    if (pl.id === 'free')
      return (
        <ButtonLink variant="ghost" block to={signedIn ? '/dashboard/billing' : '/signup'}>
          {signedIn ? 'Downgrade in billing' : 'Start free'}
        </ButtonLink>
      );
    return (
      <Button variant={pl.highlight ? 'primary' : 'ghost'} block disabled={busy} onClick={() => onChoose(pl.id)}>
        {currentPlan && currentPlan !== 'free' ? `Switch to ${pl.name}` : `Start ${pl.name}`}
      </Button>
    );
  };
  return (
    <div className="plans">
      {plans.map((pl) => (
        <PlanCard key={pl.id} plan={pl} interval={interval} oneTime={billing.oneTime} cta={cta(pl)} />
      ))}
    </div>
  );
}

export function ComparePlansLink() {
  return (
    <p className="small muted center mt-22">
      <Link to="/pricing">
        Compare plans and yearly pricing <Icon name="arrow" size={13} />
      </Link>
    </p>
  );
}
