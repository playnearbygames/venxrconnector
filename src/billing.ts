import { createHmac } from 'node:crypto';
import { config } from './config.js';
import { safeEqual } from './crypto.js';
import { one, query } from './db.js';
import { type Interval, type Plan, type PlanId, PLANS, planForPriceId } from './plans.js';

/**
 * Paddle Billing: checkout runs in the browser (Paddle.js overlay on /pricing); Paddle tells us what
 * happened through webhooks (/webhooks/paddle). We never see card details.
 */

export interface Subscription {
  id: string;
  user_id: string;
  provider: string;
  provider_customer_id: string | null;
  provider_subscription_id: string;
  plan: PlanId;
  billing_interval: Interval;
  status: string;
  current_period_start: Date | null;
  current_period_end: Date | null;
  cancel_at_period_end: boolean;
}

const LIVE_STATUSES = ['active', 'trialing', 'past_due'];

/** The user's newest subscription that still grants access, if any. */
export const activeSubscription = (userId: string) =>
  one<Subscription>(
    `select * from subscriptions where user_id = $1 and status = any($2)
        and (provider not in ('manual', 'dodo_once') or current_period_end is null or current_period_end > now())
      order by updated_at desc limit 1`,
    [userId, LIVE_STATUSES],
  );

export const latestSubscription = (userId: string) =>
  one<Subscription>(`select * from subscriptions where user_id = $1 order by updated_at desc limit 1`, [userId]);

/** The plan whose limits apply to this user right now. */
export async function planFor(userId: string): Promise<{ plan: Plan; subscription: Subscription | null }> {
  const sub = await activeSubscription(userId);
  return { plan: PLANS[(sub?.plan as PlanId) ?? 'free'] ?? PLANS.free, subscription: sub };
}

// ---------------- Webhooks ----------------

/** Paddle-Signature: "ts=1671552777;h1=<hex hmac-sha256 of `${ts}:${rawBody}`>". */
export function verifyPaddleSignature(rawBody: Buffer, header: string | undefined, toleranceSec = 300): boolean {
  if (!header || !config.paddle.webhookSecret) return false;
  const parts = Object.fromEntries(header.split(';').map((p) => p.split('=') as [string, string]));
  const ts = Number(parts.ts);
  if (!ts || !parts.h1 || Math.abs(Date.now() / 1000 - ts) > toleranceSec) return false;
  const expected = createHmac('sha256', config.paddle.webhookSecret).update(`${ts}:`).update(rawBody).digest('hex');
  return safeEqual(expected, parts.h1);
}

interface PaddleEvent {
  event_id: string;
  event_type: string;
  occurred_at: string;
  data: any;
}

/** Stores the event (idempotently) and applies subscription changes. Returns false if it was a duplicate. */
export async function handlePaddleEvent(evt: PaddleEvent): Promise<boolean> {
  const inserted = await one<{ id: number }>(
    `insert into billing_events(provider, event_id, event_type, payload) values ('paddle', $1, $2, $3)
     on conflict (provider, event_id) do update set error = null where billing_events.processed = false returning id`,
    [evt.event_id, evt.event_type, JSON.stringify(evt)],
  );
  if (!inserted) return false;
  try {
    if (evt.event_type.startsWith('subscription.')) await applySubscription(evt.data);
    await query('update billing_events set processed = true where id = $1', [inserted.id]);
  } catch (err) {
    await query('update billing_events set error = $2 where id = $1', [inserted.id, (err as Error).message.slice(0, 1000)]);
    throw err;
  }
  return true;
}

async function applySubscription(s: any) {
  const priceId: string | undefined = s.items?.[0]?.price?.id;
  const mapped = priceId ? planForPriceId(priceId) : null;
  // custom_data.user_id is set by our checkout; fall back to a subscription we already know.
  let userId: string | undefined = s.custom_data?.user_id;
  if (!userId) {
    const known = await one<{ user_id: string }>('select user_id from subscriptions where provider_subscription_id = $1', [s.id]);
    userId = known?.user_id;
  }
  if (!userId) throw new Error(`Subscription ${s.id} has no custom_data.user_id`);
  if (!mapped) throw new Error(`Unknown Paddle price ${priceId}; set the PADDLE_PRICE_* env vars`);

  await query(
    `insert into subscriptions
       (user_id, provider, provider_customer_id, provider_subscription_id, plan, billing_interval, status,
        current_period_start, current_period_end, cancel_at_period_end, raw)
     values ($1, 'paddle', $2, $3, $4, $5, $6, $7, $8, $9, $10)
     on conflict (provider_subscription_id) do update set
       provider_customer_id = excluded.provider_customer_id, plan = excluded.plan,
       billing_interval = excluded.billing_interval, status = excluded.status,
       current_period_start = excluded.current_period_start, current_period_end = excluded.current_period_end,
       cancel_at_period_end = excluded.cancel_at_period_end, raw = excluded.raw, updated_at = now()`,
    [
      userId,
      s.customer_id ?? null,
      s.id,
      mapped.plan,
      mapped.interval,
      s.status,
      s.current_billing_period?.starts_at ?? null,
      s.current_billing_period?.ends_at ?? null,
      s.scheduled_change?.action === 'cancel',
      JSON.stringify(s),
    ],
  );
}

// ---------------- Paddle API ----------------

async function paddleApi(method: string, path: string, body?: unknown): Promise<any> {
  const res = await fetch(`${config.paddle.apiBase}${path}`, {
    method,
    headers: { authorization: `Bearer ${config.paddle.apiKey}`, 'content-type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal: AbortSignal.timeout(20_000),
  });
  const json: any = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(`Paddle ${method} ${path}: ${json?.error?.detail ?? res.statusText}`);
  return json.data;
}

/** A one-time link to Paddle's customer portal (update card, see invoices, change or cancel the plan). */
export async function customerPortalUrl(sub: Subscription): Promise<string> {
  if (!sub.provider_customer_id) throw new Error('No Paddle customer on this subscription');
  const data = await paddleApi('POST', `/customers/${sub.provider_customer_id}/portal-sessions`, {
    subscription_ids: [sub.provider_subscription_id],
  });
  return data?.urls?.general?.overview;
}

/** Switches an existing subscription to another plan/interval, prorated immediately. */
export async function changePlan(sub: Subscription, priceId: string): Promise<void> {
  await paddleApi('PATCH', `/subscriptions/${sub.provider_subscription_id}`, {
    items: [{ price_id: priceId, quantity: 1 }],
    proration_billing_mode: 'prorated_immediately',
  });
}
