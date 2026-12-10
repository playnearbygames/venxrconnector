/**
 * Build-time copy of the plans (mirrors backend/app/services/plans.py). Pre-rendered pages use it; the live
 * values from /api/v1/meta replace it after hydration.
 */

export type PlanId = 'free' | 'starter' | 'pro' | 'agency';
export type Interval = 'month' | 'year';

export interface Plan {
  id: PlanId;
  name: string;
  tagline: string;
  monthly: number;
  yearly: number;
  calls: number;
  accounts: number;
  features: string[];
  highlight: boolean;
}

export const PLAN_IDS: PlanId[] = ['free', 'starter', 'pro', 'agency'];
export const PAID_PLAN_IDS: PlanId[] = ['starter', 'pro', 'agency'];

export const isPlanId = (v: unknown): v is PlanId => typeof v === 'string' && (PLAN_IDS as string[]).includes(v);
export const isPaidPlanId = (v: unknown): v is PlanId => isPlanId(v) && v !== 'free';

export const DEFAULT_PLANS: Plan[] = [
  {
    id: 'free',
    name: 'Free',
    tagline: 'Try it with one ad account',
    monthly: 0,
    yearly: 0,
    calls: 50,
    accounts: 1,
    features: ['50 tool calls / month', '1 ad account', 'Meta Ads and Google Ads', 'All read and write tools', 'Call log (7 days)'],
    highlight: false,
  },
  {
    id: 'starter',
    name: 'Starter',
    tagline: 'For solo marketers and founders',
    monthly: 29,
    yearly: 290,
    calls: 1000,
    accounts: 3,
    features: [
      '1,000 tool calls / month',
      '3 ad accounts',
      'Meta Ads and Google Ads',
      'Full call log and traces (30 days)',
      'Email support',
    ],
    highlight: false,
  },
  {
    id: 'pro',
    name: 'Pro',
    tagline: 'For growth teams running real budgets',
    monthly: 79,
    yearly: 790,
    calls: 5000,
    accounts: 10,
    features: [
      '5,000 tool calls / month',
      '10 ad accounts',
      'Everything in Starter',
      'Call log and traces (90 days)',
      'Priority email support',
    ],
    highlight: true,
  },
  {
    id: 'agency',
    name: 'Agency',
    tagline: 'For agencies managing many clients',
    monthly: 199,
    yearly: 1990,
    calls: 25000,
    accounts: 30,
    features: [
      '25,000 tool calls / month',
      '30 ad accounts',
      'Everything in Pro',
      'Call log and traces (1 year)',
      'Priority chat support',
    ],
    highlight: false,
  },
];

export const RETENTION_LABEL: Record<PlanId, string> = { free: '7 days', starter: '30 days', pro: '90 days', agency: '1 year' };
export const SUPPORT_LABEL: Record<PlanId, string> = {
  free: 'Community',
  starter: 'Email',
  pro: 'Priority email',
  agency: 'Priority chat',
};

/** Plan display name, falling back to the raw id for unknown plans. */
export const planName = (id: string | null | undefined, plans: Plan[] = DEFAULT_PLANS) =>
  plans.find((p) => p.id === id)?.name ?? id ?? '';
