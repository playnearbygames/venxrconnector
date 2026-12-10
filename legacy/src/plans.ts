import { config } from './config.js';

/**
 * Plans and their limits. Prices are in USD; the Paddle price IDs come from env (see .env.example and
 * `npm run paddle:setup`, which creates the products and prints the IDs).
 *
 * Limits:
 *   - calls:    MCP tool calls per calendar month (UTC). Blocked calls don't count.
 *   - accounts: ad accounts (Meta ad accounts + Google Ads customers) the AI may act on.
 */
export type PlanId = 'free' | 'starter' | 'pro' | 'agency';
export type Interval = 'month' | 'year';

export interface Plan {
  id: PlanId;
  name: string;
  tagline: string;
  monthly: number; // USD per month, billed monthly
  yearly: number; // USD per year, billed yearly
  calls: number;
  accounts: number;
  features: string[];
  highlight?: boolean;
}

export const PLANS: Record<PlanId, Plan> = {
  free: {
    id: 'free',
    name: 'Free',
    tagline: 'Try it with one ad account',
    monthly: 0,
    yearly: 0,
    calls: 50,
    accounts: 1,
    features: ['50 tool calls / month', '1 ad account', 'Meta Ads and Google Ads', 'All read and write tools', 'Call log (7 days)'],
  },
  starter: {
    id: 'starter',
    name: 'Starter',
    tagline: 'For solo marketers and founders',
    monthly: 29,
    yearly: 290,
    calls: 1000,
    accounts: 3,
    features: ['1,000 tool calls / month', '3 ad accounts', 'Meta Ads and Google Ads', 'Full call log and traces (30 days)', 'Email support'],
  },
  pro: {
    id: 'pro',
    name: 'Pro',
    tagline: 'For growth teams running real budgets',
    monthly: 79,
    yearly: 790,
    calls: 5000,
    accounts: 10,
    features: ['5,000 tool calls / month', '10 ad accounts', 'Everything in Starter', 'Call log and traces (90 days)', 'Priority email support'],
    highlight: true,
  },
  agency: {
    id: 'agency',
    name: 'Agency',
    tagline: 'For agencies managing many clients',
    monthly: 199,
    yearly: 1990,
    calls: 25000,
    accounts: 30,
    features: ['25,000 tool calls / month', '30 ad accounts', 'Everything in Pro', 'Call log and traces (1 year)', 'Priority chat support'],
  },
};

export const PAID_PLANS: PlanId[] = ['starter', 'pro', 'agency'];
export const LOG_RETENTION_DAYS: Record<PlanId, number> = { free: 7, starter: 30, pro: 90, agency: 365 };

/** Paddle price ID for a plan + interval, from env, e.g. PADDLE_PRICE_PRO_YEAR. */
export const priceIdFor = (plan: PlanId, interval: Interval) =>
  process.env[`PADDLE_PRICE_${plan.toUpperCase()}_${interval.toUpperCase()}`] ?? '';

/** Reverse lookup used by the webhook: which plan + interval is this Paddle price? */
export function planForPriceId(priceId: string): { plan: PlanId; interval: Interval } | null {
  for (const plan of PAID_PLANS)
    for (const interval of ['month', 'year'] as Interval[]) if (priceIdFor(plan, interval) === priceId) return { plan, interval };
  return null;
}

// ---------------- RevenueCat mapping ----------------
// In RevenueCat, create one entitlement per plan (identifiers: starter, pro, agency) and one offering whose
// packages are named starter_monthly, starter_annual, pro_monthly, … Override any name with env vars.

/** RevenueCat entitlement identifier for a plan, e.g. REVENUECAT_ENTITLEMENT_PRO (default "pro"). */
export const entitlementFor = (plan: PlanId) => process.env[`REVENUECAT_ENTITLEMENT_${plan.toUpperCase()}`] || plan;

/** RevenueCat package identifier, e.g. REVENUECAT_PACKAGE_PRO_YEAR (default "pro_annual"). */
export const packageFor = (plan: PlanId, interval: Interval) =>
  process.env[`REVENUECAT_PACKAGE_${plan.toUpperCase()}_${interval.toUpperCase()}`] || `${plan}_${interval === 'year' ? 'annual' : 'monthly'}`;

/** Highest plan among a set of active entitlement identifiers. */
export function planForEntitlements(ids: string[]): PlanId | null {
  for (const plan of ['agency', 'pro', 'starter'] as PlanId[]) if (ids.includes(entitlementFor(plan))) return plan;
  return null;
}

// ---------------- Dodo Payments mapping ----------------
// Create one subscription product per plan and interval in the Dodo dashboard and put their IDs in env.

/** Dodo product ID for a plan + interval, from env, e.g. DODO_PRODUCT_PRO_YEAR. */
export const dodoProductFor = (plan: PlanId, interval: Interval) =>
  process.env[`DODO_PRODUCT_${plan.toUpperCase()}_${interval.toUpperCase()}`] ?? '';

/** Reverse lookup used by the webhook: which plan + interval is this Dodo product? */
export function planForDodoProduct(productId: string): { plan: PlanId; interval: Interval } | null {
  for (const plan of PAID_PLANS)
    for (const interval of ['month', 'year'] as Interval[]) if (productId && dodoProductFor(plan, interval) === productId) return { plan, interval };
  return null;
}

const dodoConfigured = () =>
  Boolean(config.dodo.apiKey && config.dodo.webhookSecret && (config.dodo.oneTimeProductId || PAID_PLANS.every((p) => dodoProductFor(p, 'month'))));

const paddleConfigured = () =>
  Boolean(config.paddle.apiKey && config.paddle.clientToken && config.paddle.webhookSecret && PAID_PLANS.every((p) => priceIdFor(p, 'month')));
const revenuecatConfigured = () =>
  Boolean(config.revenuecat.purchaseLinkToken && config.revenuecat.secretKey && (config.revenuecat.webhookAuth || config.revenuecat.webhookSigningSecret));

/** True when checkout can take money with the selected billing provider. */
export const billingConfigured = () =>
  config.billingProvider === 'dodo' ? dodoConfigured() : config.billingProvider === 'revenuecat' ? revenuecatConfigured() : paddleConfigured();
