import { createHmac, timingSafeEqual } from 'node:crypto';
import { config } from './config.js';
import { one, query } from './db.js';
import type { Subscription } from './billing.js';
import { type Interval, type PlanId, PLANS, dodoProductFor, planForDodoProduct } from './plans.js';

/**
 * Dodo Payments (Merchant of Record). Checkout is Dodo's hosted page: we create a Checkout Session
 * server-side and redirect to its URL. Dodo reports what happened through webhooks (/webhooks/dodo,
 * Standard Webhooks signatures). Customers manage cards, invoices and cancellation in Dodo's portal.
 *
 * API: https://docs.dodopayments.com/api-reference  (test: test.dodopayments.com, live: live.dodopayments.com)
 */

export class DodoError extends Error {}

async function dodoApi(method: string, path: string, body?: unknown): Promise<any> {
  const res = await fetch(`${config.dodo.apiBase}${path}`, {
    method,
    headers: { authorization: `Bearer ${config.dodo.apiKey}`, 'content-type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal: AbortSignal.timeout(20_000),
  });
  const text = await res.text();
  let json: any = {};
  try {
    json = text ? JSON.parse(text) : {};
  } catch {
    /* non-JSON error page */
  }
  if (!res.ok) throw new DodoError(`Dodo ${method} ${path.split('?')[0]}: ${json?.message ?? json?.error ?? json?.code ?? res.statusText} (HTTP ${res.status})`);
  return json;
}

// ---------------- Checkout ----------------

/** One-time mode: a single "Pay What You Want" product, charged the plan's price once per period bought. */
export const dodoOneTime = () => Boolean(config.dodo.oneTimeProductId);

const priceCents = (plan: PlanId, interval: Interval) => Math.round((interval === 'year' ? PLANS[plan].yearly : PLANS[plan].monthly) * 100);

/** Creates a hosted checkout for a plan and returns the URL to send the user to. */
export async function createDodoCheckout(user: { id: string; email: string }, plan: PlanId, interval: Interval): Promise<string> {
  if (dodoOneTime()) return createOneTimeCheckout(user, plan, interval);
  const productId = dodoProductFor(plan, interval);
  if (!productId) throw new DodoError(`No Dodo product configured for ${plan} (${interval}). Set DODO_PRODUCT_${plan.toUpperCase()}_${interval.toUpperCase()}.`);
  // Reuse the Dodo customer from an earlier subscription so their saved details carry over.
  const previous = await one<{ provider_customer_id: string | null }>(
    `select provider_customer_id from subscriptions where user_id = $1 and provider = 'dodo' and provider_customer_id is not null
      order by updated_at desc limit 1`,
    [user.id],
  );
  const session = await dodoApi('POST', '/checkouts', {
    product_cart: [{ product_id: productId, quantity: 1 }],
    customer: previous?.provider_customer_id ? { customer_id: previous.provider_customer_id } : { email: user.email },
    return_url: `${config.baseUrl}/dashboard/billing?checkout=success`,
    metadata: { user_id: user.id, plan, interval },
  });
  if (!session?.checkout_url) throw new DodoError('Dodo did not return a checkout URL');
  return session.checkout_url;
}

/**
 * One-time purchase of a plan for 1 month / 1 year. We remember who started each checkout session
 * (billing_events, provider 'dodo_checkout') so the payment webhook never depends on Dodo copying
 * our metadata onto the payment.
 */
async function createOneTimeCheckout(user: { id: string; email: string }, plan: PlanId, interval: Interval): Promise<string> {
  const amount = priceCents(plan, interval);
  const previous = await one<{ provider_customer_id: string | null }>(
    `select provider_customer_id from subscriptions where user_id = $1 and provider like 'dodo%' and provider_customer_id is not null
      order by updated_at desc limit 1`,
    [user.id],
  );
  const session = await dodoApi('POST', '/checkouts', {
    product_cart: [{ product_id: config.dodo.oneTimeProductId, quantity: 1, amount }],
    customer: previous?.provider_customer_id ? { customer_id: previous.provider_customer_id } : { email: user.email },
    return_url: `${config.baseUrl}/dashboard/billing?checkout=success`,
    metadata: { user_id: user.id, plan, interval },
  });
  if (!session?.checkout_url || !session?.session_id) throw new DodoError('Dodo did not return a checkout URL');
  await query(
    `insert into billing_events(provider, event_id, event_type, payload, processed) values ('dodo_checkout', $1, 'checkout.created', $2, true)
     on conflict (provider, event_id) do nothing`,
    [session.session_id, JSON.stringify({ user_id: user.id, plan, interval, amount, currency: 'USD' })],
  );
  return session.checkout_url;
}

/** Grants the plan bought by a successful one-time payment. Idempotent per payment. */
async function applyOneTimePayment(paymentId: string): Promise<void> {
  const p = await dodoApi('GET', `/payments/${encodeURIComponent(paymentId)}`);
  if (p.status !== 'succeeded') return;
  if (!(p.product_cart ?? []).some((i: any) => i.product_id === config.dodo.oneTimeProductId)) return; // not a plan purchase

  // What was bought, and by whom: our own record of the checkout session first, then metadata.
  const started = p.checkout_session_id
    ? await one<{ payload: any }>(`select payload from billing_events where provider = 'dodo_checkout' and event_id = $1`, [p.checkout_session_id])
    : null;
  const order = started?.payload ?? p.metadata ?? {};
  const plan = order.plan as PlanId;
  const interval: Interval = order.interval === 'year' ? 'year' : 'month';
  if (!PLANS[plan] || plan === 'free') throw new DodoError(`Payment ${paymentId}: unknown plan "${order.plan}"`);
  let userId: string | undefined = order.user_id;
  if (!userId && p.customer?.email) userId = (await one<{ id: string }>('select id from users where lower(email) = lower($1)', [p.customer.email]))?.id;
  if (!userId) throw new DodoError(`Payment ${paymentId} could not be matched to a user`);

  // In USD the amount before tax must cover the plan (Dodo already enforces the session amount; this is a backstop).
  if (p.currency === 'USD' && Number(p.total_amount) - Number(p.tax ?? 0) < priceCents(plan, interval))
    throw new DodoError(`Payment ${paymentId}: paid ${p.total_amount - (p.tax ?? 0)} cents, ${plan}/${interval} costs ${priceCents(plan, interval)}`);

  // Buying the same plan again extends it; a different plan starts now.
  const current = await one<{ current_period_end: Date }>(
    `select current_period_end from subscriptions where user_id = $1 and provider = 'dodo_once' and plan = $2
        and status = 'active' and current_period_end > now() order by current_period_end desc limit 1`,
    [userId, plan],
  );
  const start = current?.current_period_end ?? new Date();
  await query(
    `insert into subscriptions
       (user_id, provider, provider_customer_id, provider_subscription_id, plan, billing_interval, status,
        current_period_start, current_period_end, cancel_at_period_end, raw)
     values ($1, 'dodo_once', $2, $3, $4, $5, 'active', $6, $6::timestamptz + $7::interval, true, $8)
     on conflict (provider_subscription_id) do nothing`,
    [userId, p.customer?.customer_id ?? null, p.payment_id, plan, interval, start, interval === 'year' ? '1 year' : '1 month', JSON.stringify(p)],
  );
}

/** A one-time link to Dodo's customer portal (card, invoices, cancel). */
export async function dodoPortalUrl(sub: Subscription): Promise<string> {
  if (!sub.provider_customer_id) throw new DodoError('No Dodo customer on this subscription');
  const returnUrl = encodeURIComponent(`${config.baseUrl}/dashboard/billing`);
  const data = await dodoApi('POST', `/customers/${encodeURIComponent(sub.provider_customer_id)}/customer-portal/session?return_url=${returnUrl}`);
  if (!data?.link) throw new DodoError('Dodo did not return a portal link');
  return data.link;
}

/** Moves an existing subscription to another plan/interval, prorated now. */
export async function dodoChangePlan(sub: Subscription, plan: PlanId, interval: Interval): Promise<void> {
  const productId = dodoProductFor(plan, interval);
  if (!productId) throw new DodoError(`No Dodo product configured for ${plan} (${interval}).`);
  await dodoApi('POST', `/subscriptions/${encodeURIComponent(sub.provider_subscription_id)}/change-plan`, {
    product_id: productId,
    quantity: 1,
    proration_billing_mode: 'prorated_immediately',
  });
  // The subscription.plan_changed webhook updates our row; sync now too so the page shows it at once.
  await syncDodoSubscription(sub.provider_subscription_id).catch((err) => console.warn('[dodo] sync after plan change failed', (err as Error).message));
}

// ---------------- Webhooks ----------------

/**
 * Standard Webhooks: HMAC-SHA256 over `${webhook-id}.${webhook-timestamp}.${rawBody}` with the base64 key
 * after "whsec_", base64-encoded; webhook-signature holds space-separated "v1,<sig>" entries.
 */
export function verifyDodoWebhook(raw: Buffer, h: { id?: string; timestamp?: string; signature?: string }, toleranceSec = 300): boolean {
  const secret = config.dodo.webhookSecret;
  if (!secret || !h.id || !h.timestamp || !h.signature) return false;
  const ts = Number(h.timestamp);
  if (!Number.isFinite(ts) || Math.abs(Date.now() / 1000 - ts) > toleranceSec) return false;
  const key = Buffer.from(secret.startsWith('whsec_') ? secret.slice(6) : secret, 'base64');
  const expected = createHmac('sha256', key).update(`${h.id}.${h.timestamp}.`).update(raw).digest();
  return h.signature.split(' ').some((part) => {
    const [version, sig] = part.split(',');
    if (version !== 'v1' || !sig) return false;
    const given = Buffer.from(sig, 'base64');
    return given.length === expected.length && timingSafeEqual(given, expected);
  });
}

interface DodoEvent {
  business_id?: string;
  type: string;
  timestamp?: string;
  data: any;
}

/** Stores the event (idempotent on webhook-id) and applies subscription changes. False if it was a duplicate. */
export async function handleDodoEvent(webhookId: string, evt: DodoEvent): Promise<boolean> {
  const inserted = await one<{ id: number }>(
    `insert into billing_events(provider, event_id, event_type, payload) values ('dodo', $1, $2, $3)
     on conflict (provider, event_id) do update set error = null where billing_events.processed = false returning id`,
    [webhookId, evt.type, JSON.stringify(evt)],
  );
  if (!inserted) return false;
  try {
    const subId: string | undefined = evt.data?.subscription_id;
    if (evt.type === 'payment.succeeded' && evt.data?.payment_id && !subId) {
      await applyOneTimePayment(evt.data.payment_id);
    } else if (evt.type === 'refund.succeeded' && evt.data?.payment_id && evt.data?.is_partial !== true) {
      // A full refund of a one-time purchase ends that plan period.
      await query(`update subscriptions set status = 'canceled', updated_at = now() where provider = 'dodo_once' and provider_subscription_id = $1`, [evt.data.payment_id]);
    } else if (subId && (evt.type.startsWith('subscription.') || evt.data?.payload_type === 'Subscription')) {
      // Fetch the subscription instead of trusting the event body: always current, and out-of-order
      // deliveries can't roll the row back to an older state.
      await syncDodoSubscription(subId, evt.data);
    }
    await query('update billing_events set processed = true where id = $1', [inserted.id]);
  } catch (err) {
    await query('update billing_events set error = $2 where id = $1', [inserted.id, (err as Error).message.slice(0, 1000)]);
    throw err;
  }
  return true;
}

/**
 * Dodo status → ours. Access is granted for active / trialing / past_due (see billing.ts LIVE_STATUSES).
 * past_due is Dodo's retry grace period; on_hold means renewal failed and retries stopped.
 */
const STATUS: Record<string, string> = {
  active: 'active',
  past_due: 'past_due',
  on_hold: 'paused',
  paused: 'paused',
  pending: 'incomplete',
  failed: 'incomplete',
  cancelled: 'canceled',
  expired: 'canceled',
};

/** Pulls a subscription from Dodo and upserts our row. `hint` is the webhook body, used only to find the user. */
export async function syncDodoSubscription(subscriptionId: string, hint?: any): Promise<void> {
  const s = await dodoApi('GET', `/subscriptions/${encodeURIComponent(subscriptionId)}`);
  const mapped = planForDodoProduct(s.product_id);
  if (!mapped) throw new DodoError(`Unknown Dodo product ${s.product_id}; set the DODO_PRODUCT_* env vars`);

  // Who is this? Our checkout metadata, then a row we already have, then the customer's email.
  let userId: string | undefined = s.metadata?.user_id ?? hint?.metadata?.user_id;
  if (!userId) {
    const known = await one<{ user_id: string }>('select user_id from subscriptions where provider_subscription_id = $1', [s.subscription_id]);
    userId = known?.user_id;
  }
  const email: string | undefined = s.customer?.email ?? hint?.customer?.email;
  if (!userId && email) {
    const u = await one<{ id: string }>('select id from users where lower(email) = lower($1)', [email]);
    userId = u?.id;
  }
  if (!userId) throw new DodoError(`Dodo subscription ${s.subscription_id} could not be matched to a user`);

  await query(
    `insert into subscriptions
       (user_id, provider, provider_customer_id, provider_subscription_id, plan, billing_interval, status,
        current_period_start, current_period_end, cancel_at_period_end, raw)
     values ($1, 'dodo', $2, $3, $4, $5, $6, $7, $8, $9, $10)
     on conflict (provider_subscription_id) do update set
       provider_customer_id = excluded.provider_customer_id, plan = excluded.plan,
       billing_interval = excluded.billing_interval, status = excluded.status,
       current_period_start = excluded.current_period_start, current_period_end = excluded.current_period_end,
       cancel_at_period_end = excluded.cancel_at_period_end, raw = excluded.raw, updated_at = now()`,
    [
      userId,
      s.customer?.customer_id ?? null,
      s.subscription_id,
      mapped.plan,
      mapped.interval,
      STATUS[s.status] ?? s.status,
      s.previous_billing_date ?? null,
      s.next_billing_date ?? null,
      Boolean(s.cancel_at_next_billing_date),
      JSON.stringify(s),
    ],
  );
}
