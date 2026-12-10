import { useEffect, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router';
import { useMe } from '../../api/auth.ts';
import { useBilling } from '../../api/billing.ts';
import { useMeta } from '../../api/public.ts';
import { ButtonAnchor } from '../../components/Button.tsx';
import { Flash } from '../../components/Flash.tsx';
import { Icon } from '../../components/Icon.tsx';
import { useHead } from '../../lib/head.tsx';
import { num } from '../../lib/format.ts';
import { type Interval, isPaidPlanId, type Plan, RETENTION_LABEL, SUPPORT_LABEL } from '../../lib/plans.ts';
import { useIsClient } from '../../lib/useIsClient.ts';
import { useChoosePlan } from '../billing/useChoosePlan.ts';
import { Faq, type FaqItem } from './Faq.tsx';
import { PricingPlanCards } from './PlanCards.tsx';

const COMPARE_ROWS: [string, (pl: Plan) => string][] = [
  ['Tool calls per month', (pl) => num(pl.calls)],
  ['Accounts, across all platforms', (pl) => String(pl.accounts)],
  ['Meta Ads and Google Ads tools (read + write)', () => '✓'],
  ['Every other supported platform (read + write)', () => '✓'],
  ['Claude, ChatGPT, Cursor and any MCP client', () => '✓'],
  ['OAuth connect and private API link', () => '✓'],
  ['Call log and upstream traces', (pl) => RETENTION_LABEL[pl.id]],
  ['Support', (pl) => SUPPORT_LABEL[pl.id]],
];

function billingFaq(processor: string, oneTime: boolean): FaqItem[] {
  return [
    [
      'Who processes payments?',
      `${processor}, our reseller and Merchant of Record, handles checkout, invoices and sales tax / VAT. Your card details never reach our servers.`,
    ],
    [
      'What happens when I hit my monthly limit?',
      'Your AI gets a clear message that the limit was reached, and nothing else runs until the next month or until you upgrade. Upgrades apply immediately.',
    ],
    oneTime
      ? [
          'How does payment work?',
          'You pay once for 1 month or 12 months of a plan. Nothing renews automatically: when the period ends you move to the Free plan until you buy again. Buying the same plan again extends it; buying a different plan switches to it right away.',
        ]
      : ['Can I change plans?', 'Yes, any time. Upgrades and downgrades are prorated automatically.'],
    [
      'Do you offer refunds?',
      <>
        New subscriptions can be refunded within 14 days if the service did not work for you. See our{' '}
        <Link to="/refunds">refund policy</Link>.
      </>,
    ],
    [
      'Is there a free trial?',
      'The Free plan is free forever with 50 calls a month, so you can try everything before paying.',
    ],
  ];
}

export default function PricingPage() {
  const meta = useMeta();
  const { brand, plans, billing, paymentProcessor, supportEmail } = meta;
  const [params] = useSearchParams();
  const isClient = useIsClient();
  const me = useMe();
  const user = isClient ? me.data : undefined;
  const signedIn = Boolean(user);
  const billingInfo = useBilling(signedIn);
  const currentPlan = signedIn ? (billingInfo.data?.subscription?.plan ?? 'free') : null;
  const { choose, error, busy } = useChoosePlan({ signedIn, currentPlan });

  // ?interval=year preselects yearly prices; the toggle overrides it.
  const [picked, setPicked] = useState<Interval | null>(null);
  const interval: Interval = picked ?? (isClient && params.get('interval') === 'year' ? 'year' : 'month');

  useHead(
    `Pricing · ${brand}`,
    `${brand} plans: ${plans.map((p) => `${p.name}${p.monthly ? ` $${p.monthly}` : ''}`).join(', ')} per month.`,
  );

  // Back from sign-up with ?plan=pro: continue straight to checkout once we know the current plan.
  const preselect = params.get('plan');
  const started = useRef(false);
  useEffect(() => {
    if (started.current || !signedIn || !billingInfo.data || !isPaidPlanId(preselect)) return;
    started.current = true;
    choose(preselect, params.get('interval') === 'year' ? 'year' : 'month');
  }, [signedIn, billingInfo.data, preselect, params, choose]);

  return (
    <>
      <section className="page-hero">
        <div className="container">
          <span className="pill">Pricing</span>
          <h1>Plans that grow with your accounts</h1>
          <p>
            Every plan includes every tool on every platform we support. Pay for tool calls and accounts, never a
            percentage of ad spend.
          </p>
          <div className="mt-28">
            <div className="toggle" role="group" aria-label="Billing period">
              <button type="button" aria-pressed={interval === 'month'} onClick={() => setPicked('month')}>
                Monthly
              </button>
              <button type="button" aria-pressed={interval === 'year'} onClick={() => setPicked('year')}>
                Yearly <span className="save">2 months free</span>
              </button>
            </div>
          </div>
        </div>
      </section>
      <div className="container pb-40">
        {error && <Flash kind="err">{error}</Flash>}
        <PricingPlanCards
          interval={interval}
          currentPlan={currentPlan}
          signedIn={signedIn}
          busy={busy}
          onChoose={(plan) => choose(plan, interval)}
        />
        <div className="card enterprise">
          <div>
            <h3 className="fs-18">Enterprise</h3>
            <p className="muted small mt-4">
              Unlimited accounts, custom call volume, SSO, DPA, invoicing and a dedicated contact.
            </p>
          </div>
          <ButtonAnchor
            variant="ghost"
            href={`mailto:${supportEmail}?subject=${encodeURIComponent(`${brand} Enterprise`)}`}
          >
            Talk to us
          </ButtonAnchor>
        </div>
        {!billing.ready && (
          <div className="note mt-18">
            <Icon name="alert" />
            <span>Checkout isn&apos;t configured on this server yet. Plans are shown for reference.</span>
          </div>
        )}

        <h2 className="section-title">Compare plans</h2>
        <div className="card table-wrap">
          <table className="compare">
            <thead>
              <tr>
                <th />
                {plans.map((pl) => (
                  <th key={pl.id}>{pl.name}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {COMPARE_ROWS.map(([label, value]) => (
                <tr key={label}>
                  <td>{label}</td>
                  {plans.map((pl) => (
                    <td key={pl.id}>{value(pl)}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        <h2 className="section-title section-title-faq">Billing questions</h2>
        <Faq items={billingFaq(paymentProcessor, billing.oneTime)} />
      </div>
    </>
  );
}
