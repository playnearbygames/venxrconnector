import { createHmac } from 'node:crypto';
import { config } from './config.js';
import { safeEqual } from './crypto.js';
import { one, query } from './db.js';
import { type Interval, type PlanId, PAID_PLANS, packageFor, planForEntitlements } from './plans.js';

/**
 * RevenueCat billing.
 *
 *   Checkout  → our /billing/checkout redirects to a RevenueCat Web Purchase Link
 *               (https://pay.rev.cat/<token>/<user id>?package_id=pro_monthly&email=…), which runs the
 *               processor's checkout (Paddle or Stripe). RevenueCat sends the buyer back to /dashboard/billing.
 *   Webhook   → POST /webhooks/revenuecat. We verify it, store it once, then ask RevenueCat for the customer's
 *               current entitlements (the source of truth) and update our subscriptions row.
 *   Manage    → the customer's management_url from RevenueCat (Paddle customer portal or RevenueCat's).
 *
 * The RevenueCat app_user_id is our users.id.
 */

/** REVENUECAT_API_BASE is only for pointing tests at a mock server. */
const API = process.env.REVENUECAT_API_BASE || 'https://api.revenuecat.com/v1';

export class RevenueCatError extends Error {}

// ---------------- Checkout ----------------

/** Web Purchase Link for one plan, pre-filled with the user's email, returning to the billing page. */
export function purchaseLink(userId: string, email: string, plan: PlanId, interval: Interval): string {
  if (!config.revenuecat.purchaseLinkToken) throw new RevenueCatError('RevenueCat checkout is not configured (REVENUECAT_PURCHASE_LINK_TOKEN).');
  if (!PAID_PLANS.includes(plan)) throw new RevenueCatError('Unknown plan.');
  const u = new URL(`https://pay.rev.cat/${encodeURIComponent(config.revenuecat.purchaseLinkToken)}/${encodeURIComponent(userId)}`);
  u.searchParams.set('package_id', packageFor(plan, interval));
  u.searchParams.set('email', email);
  u.searchParams.set('hide_back_button', 'true');
  return u.href;
}

// ---------------- Webhook verification ----------------

/**
 * Accepts a webhook if it carries the Authorization value configured in RevenueCat and, when a signing secret
 * is set, a valid X-RevenueCat-Webhook-Signature ("t=<unix>,v1=<hex hmac-sha256 of `${t}.${rawBody}`>").
 */
export function verifyRevenueCatWebhook(raw: Buffer, authHeader: string | undefined, signatureHeader: string | undefined): boolean {
  const { webhookAuth, webhookSigningSecret } = config.revenuecat;
  if (!webhookAuth && !webhookSigningSecret) return false;
  if (webhookAuth && !safeEqual(authHeader ?? '', webhookAuth)) return false;
  if (webhookSigningSecret) {
    const parts = Object.fromEntries((signatureHeader ?? '').split(',').map((p) => p.trim().split('=') as [string, string]));
    const t = Number(parts.t);
    if (!t || !parts.v1 || Math.abs(Date.now() / 1000 - t) > 300) return false;
    const expected = createHmac('sha256', webhookSigningSecret).update(`${t}.`).update(raw).digest('hex');
    if (!safeEqual(expected, parts.v1)) return false;
  }
  return true;
}

// ---------------- Customer state ----------------

interface RcEntitlement {
  expires_date: string | null;
  grace_period_expires_date?: string | null;
  product_identifier: string;
  purchase_date: string;
}
interface RcSubscription {
  expires_date: string | null;
  unsubscribe_detected_at: string | null;
  billing_issues_detected_at: string | null;
  store: string;
  is_sandbox?: boolean;
  period_type?: string;
  management_url?: string | null;
}
export interface RcSubscriber {
  entitlements: Record<string, RcEntitlement>;
  subscriptions: Record<string, RcSubscription>;
  management_url: string | null;
}

async function rcGet<T>(path: string): Promise<T> {
  if (!config.revenuecat.secretKey) throw new RevenueCatError('REVENUECAT_SECRET_API_KEY is not set.');
  const res = await fetch(`${API}${path}`, {
    headers: { authorization: `Bearer ${config.revenuecat.secretKey}`, accept: 'application/json' },
    signal: AbortSignal.timeout(15_000),
  });
  const body: any = await res.json().catch(() => ({}));
  if (!res.ok) throw new RevenueCatError(`RevenueCat ${res.status}: ${body?.message ?? res.statusText}`);
  return body as T;
}

export const getSubscriber = async (userId: string) =>
  (await rcGet<{ subscriber: RcSubscriber }>(`/subscribers/${encodeURIComponent(userId)}`)).subscriber;

const ms = (d: string | null | undefined) => (d ? new Date(d).getTime() : null);
const isActive = (e: RcEntitlement, now = Date.now()) => {
  const end = Math.max(ms(e.expires_date) ?? Infinity, ms(e.grace_period_expires_date) ?? 0);
  return end > now;
};

/** What a RevenueCat customer is entitled to, in our terms. Pure, so it can be tested without the API. */
export function summarise(sub: RcSubscriber) {
  const active = Object.entries(sub.entitlements ?? {}).filter(([, e]) => isActive(e));
  const plan = planForEntitlements(active.map(([id]) => id));
  if (!plan) {
    // Nothing active: report the most recent one as ended.
    const last = Object.values(sub.entitlements ?? {}).sort((a, b) => (ms(b.expires_date) ?? 0) - (ms(a.expires_date) ?? 0))[0];
    return { plan: null, status: 'canceled' as const, periodEnd: last?.expires_date ?? null, cancelAtPeriodEnd: false, interval: 'month' as Interval, productId: last?.product_identifier ?? null, store: null, sandbox: false };
  }
  const ent = active.find(([id]) => planForEntitlements([id]) === plan)![1];
  const s = sub.subscriptions?.[ent.product_identifier];
  const status = s?.billing_issues_detected_at && !s.unsubscribe_detected_at ? ('past_due' as const) : ('active' as const);
  return {
    plan,
    status,
    periodEnd: ent.expires_date,
    cancelAtPeriodEnd: Boolean(s?.unsubscribe_detected_at),
    interval: (/year|annual|12m|yearly/i.test(ent.product_identifier) ? 'year' : 'month') as Interval,
    productId: ent.product_identifier,
    store: s?.store ?? null,
    sandbox: Boolean(s?.is_sandbox),
  };
}

/** Pulls the customer from RevenueCat and mirrors it into our subscriptions table (one row per user). */
export async function syncCustomer(userId: string): Promise<ReturnType<typeof summarise>> {
  const user = await one<{ id: string }>('select id from users where id = $1', [userId]);
  if (!user) throw new RevenueCatError(`Unknown app_user_id ${userId}`);
  const sub = await getSubscriber(userId);
  const s = summarise(sub);
  if (s.sandbox && !config.revenuecat.allowSandbox) return s; // never let test purchases unlock production plans
  const existing = await one('select 1 from subscriptions where provider_subscription_id = $1', [`rc_${userId}`]);
  if (!s.plan && !existing) return s; // never subscribed: nothing to record
  await query(
    `insert into subscriptions
       (user_id, provider, provider_customer_id, provider_subscription_id, plan, billing_interval, status,
        current_period_start, current_period_end, cancel_at_period_end, raw)
     values ($1::uuid, 'revenuecat', $1::text, $2, $3, $4, $5, now(), $6, $7, $8)
     on conflict (provider_subscription_id) do update set
       plan = excluded.plan, billing_interval = excluded.billing_interval, status = excluded.status,
       current_period_end = excluded.current_period_end, cancel_at_period_end = excluded.cancel_at_period_end,
       raw = excluded.raw, updated_at = now()`,
    [
      userId,
      `rc_${userId}`,
      s.plan ?? (await one<{ plan: string }>('select plan from subscriptions where provider_subscription_id = $1', [`rc_${userId}`]))?.plan ?? 'starter',
      s.interval,
      s.status,
      s.periodEnd,
      s.cancelAtPeriodEnd,
      JSON.stringify({ store: s.store, product_id: s.productId, management_url: sub.management_url, sandbox: s.sandbox }),
    ],
  );
  return s;
}

/** Stores a webhook once, then syncs the customer. Returns false for a duplicate delivery. */
export async function handleRevenueCatEvent(body: { event?: any }): Promise<boolean> {
  const e = body.event;
  if (!e?.id || !e?.type) throw new RevenueCatError('Malformed webhook');
  const inserted = await one<{ id: number }>(
    `insert into billing_events(provider, event_id, event_type, payload) values ('revenuecat', $1, $2, $3)
     on conflict (provider, event_id) do update set error = null where billing_events.processed = false returning id`,
    // custom_data.user_id keeps the admin "webhook events" views working across providers
    [e.id, e.type, JSON.stringify({ ...body, data: { custom_data: { user_id: e.app_user_id } } })],
  );
  if (!inserted) return false;
  try {
    if (e.type === 'TEST') {
      // Sent by the "Send test event" button in RevenueCat; nothing to sync.
    } else if (e.environment === 'SANDBOX' && !config.revenuecat.allowSandbox) {
      // Ignore test purchases in production.
    } else if (e.type === 'TRANSFER') {
      for (const id of [...(e.transferred_from ?? []), ...(e.transferred_to ?? [])]) await syncIfOurs(id);
    } else {
      await syncIfOurs(e.app_user_id);
    }
    await query('update billing_events set processed = true where id = $1', [inserted.id]);
  } catch (err) {
    await query('update billing_events set error = $2 where id = $1', [inserted.id, (err as Error).message.slice(0, 1000)]);
    throw err;
  }
  return true;
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
async function syncIfOurs(appUserId: string | undefined) {
  // Anonymous RevenueCat IDs ($RCAnonymousID:…) aren't our users; only our UUIDs are synced.
  if (appUserId && UUID.test(appUserId)) await syncCustomer(appUserId);
}

/** Where the customer manages their subscription (Paddle or RevenueCat customer portal). */
export async function managementUrl(userId: string): Promise<string | null> {
  const sub = await getSubscriber(userId);
  return sub.management_url ?? Object.values(sub.subscriptions ?? {}).find((s) => s.management_url)?.management_url ?? null;
}
