import { one, query } from './db.js';
import { config, googleConfigured, googleToolkitEnabled, metaConfigured, metaToolkitEnabled } from './config.js';
import { billingConfigured } from './plans.js';
import { type PlanId, PLANS } from './plans.js';
import { upstreamTools } from './mcp/metaUpstream.js';
import { clientName } from './views.js';
import { isSuperAdmin } from './repo.js';

/**
 * Read-only queries behind the admin panel (/admin/*). Everything is computed on request from
 * users, connections, subscriptions, oauth_* and tool_calls; no extra tables.
 */

const LIVE = `('active','trialing','past_due')`;
const monthlyPrice = (plan: string, interval: string) => {
  const p = PLANS[plan as PlanId];
  if (!p) return 0;
  return interval === 'year' ? p.yearly / 12 : p.monthly;
};

// ============================================================================
// Overview
// ============================================================================
export async function adminOverview() {
  const [k, subs, series, signups, topUsers, topTools, clients, errors, nearLimit] = await Promise.all([
    one<Record<string, number>>(`
      select
        (select count(*) from users)::int as users,
        (select count(*) from users where created_at > now() - interval '7 days')::int as signups7,
        (select count(*) from users where created_at > now() - interval '30 days')::int as signups30,
        (select count(distinct user_id) from tool_calls where created_at > now() - interval '1 day')::int as dau,
        (select count(distinct user_id) from tool_calls where created_at > now() - interval '7 days')::int as wau,
        (select count(distinct user_id) from tool_calls where created_at > now() - interval '30 days')::int as mau,
        (select count(distinct user_id) from connections)::int as connected_users,
        (select count(distinct user_id) from connections where platform = 'meta')::int as meta_users,
        (select count(distinct user_id) from connections where platform = 'google')::int as google_users,
        (select count(*) from connections where status = 'needs_reconnect')::int as needs_reconnect,
        (select count(*) from connections where token_expires_at between now() and now() + interval '7 days')::int as expiring7,
        (select count(distinct user_id) from oauth_tokens where revoked_at is null and refresh_expires_at > now())::int as oauth_users,
        (select count(distinct user_id) from mcp_tokens where revoked_at is null and last_used_at is not null)::int as link_users,
        (select count(*) from tool_calls where created_at > date_trunc('day', now()))::int as calls_today,
        (select count(*) from tool_calls where created_at > now() - interval '7 days')::int as calls7,
        (select count(*) from tool_calls where created_at > now() - interval '30 days')::int as calls30,
        (select count(*) from tool_calls where created_at > now() - interval '30 days' and status = 'error')::int as errors30,
        (select count(*) from tool_calls where created_at > now() - interval '30 days' and status = 'blocked')::int as blocked30,
        (select percentile_cont(0.95) within group (order by duration_ms) from tool_calls where created_at > now() - interval '7 days' and status <> 'blocked')::int as p95_7`),
    query<{ plan: string; billing_interval: string; status: string; provider: string; n: number }>(
      `select plan, billing_interval, provider,
              case when provider = 'manual' and current_period_end < now() then 'expired' else status end as status, count(*)::int as n
         from (select distinct on (user_id) * from subscriptions order by user_id, updated_at desc) s
        group by 1, 2, 3, 4`,
    ),
    query<{ day: string; success: number; error: number; blocked: number; users: number }>(
      `select to_char(d.day, 'YYYY-MM-DD') as day,
              count(t.id) filter (where t.status = 'success')::int as success,
              count(t.id) filter (where t.status = 'error')::int as error,
              count(t.id) filter (where t.status = 'blocked')::int as blocked,
              count(distinct t.user_id)::int as users
         from generate_series(current_date - 29, current_date, interval '1 day') d(day)
         left join tool_calls t on t.created_at >= d.day and t.created_at < d.day + interval '1 day'
        group by d.day order by d.day`,
    ),
    query<{ day: string; n: number }>(
      `select to_char(d.day, 'YYYY-MM-DD') as day, count(u.id)::int as n
         from generate_series(current_date - 29, current_date, interval '1 day') d(day)
         left join users u on u.created_at >= d.day and u.created_at < d.day + interval '1 day'
        group by d.day order by d.day`,
    ),
    query<{ id: string; email: string; calls: number; errors: number; last_call: Date }>(
      `select u.id, u.email, count(*)::int as calls, count(*) filter (where t.status = 'error')::int as errors, max(t.created_at) as last_call
         from tool_calls t join users u on u.id = t.user_id
        where t.created_at > now() - interval '30 days' group by u.id order by calls desc limit 8`,
    ),
    query<{ tool_name: string; calls: number; errors: number; p95: number | null }>(
      `select tool_name, count(*)::int as calls, count(*) filter (where status = 'error')::int as errors,
              percentile_cont(0.95) within group (order by duration_ms)::int as p95
         from tool_calls where created_at > now() - interval '30 days' group by 1 order by 2 desc limit 8`,
    ),
    clientBreakdown(30),
    query<{ id: string; email: string; tool_name: string; error_message: string; created_at: Date }>(
      `select t.id::text, u.email, t.tool_name, t.error_message, t.created_at
         from tool_calls t left join users u on u.id = t.user_id
        where t.status = 'error' order by t.created_at desc limit 8`,
    ),
    usersNearLimit(),
  ]);

  let mrr = 0;
  const planCounts: Record<string, number> = { free: 0, starter: 0, pro: 0, agency: 0 };
  let paying = 0;
  let comped = 0;
  for (const s of subs) {
    if (!['active', 'trialing', 'past_due'].includes(s.status)) continue;
    planCounts[s.plan] = (planCounts[s.plan] ?? 0) + s.n;
    if (s.provider === 'manual') comped += s.n;
    else {
      mrr += monthlyPrice(s.plan, s.billing_interval) * s.n;
      paying += s.n;
    }
  }
  planCounts.free = Math.max(0, (k?.users ?? 0) - paying - comped);
  const pastDue = subs.filter((s) => s.status === 'past_due').reduce((n, s) => n + s.n, 0);
  return { k: k ?? {}, mrr: Math.round(mrr), paying, comped, pastDue, planCounts, series, signups, topUsers, topTools, clients, errors, nearLimit };
}

/** Calls grouped by AI client (OAuth client name, else a name guessed from the user agent). */
export async function clientBreakdown(days: number) {
  const rows = await query<{ auth_kind: string | null; oauth_client: string | null; client_user_agent: string | null; calls: number; users: number }>(
    `select auth_kind, oauth_client, client_user_agent, count(*)::int as calls, count(distinct user_id)::int as users
       from tool_calls where created_at > now() - make_interval(days => $1)
      group by 1, 2, 3 order by 4 desc limit 300`,
    [days],
  );
  const by = new Map<string, { client: string; calls: number; oauth: number; link: number }>();
  for (const r of rows) {
    const name = r.oauth_client || clientName(r.client_user_agent);
    const e = by.get(name) ?? { client: name, calls: 0, oauth: 0, link: 0 };
    e.calls += r.calls;
    if (r.auth_kind === 'oauth') e.oauth += r.calls;
    else e.link += r.calls;
    by.set(name, e);
  }
  return [...by.values()].sort((a, b) => b.calls - a.calls);
}

/** Users at 80%+ of their monthly call quota: the best upgrade prospects. */
export async function usersNearLimit() {
  const rows = await query<{ id: string; email: string; plan: string | null; used: number }>(
    `select u.id, u.email, s.plan,
            (select count(*) from tool_calls t where t.user_id = u.id and t.status <> 'blocked'
               and t.created_at >= date_trunc('month', now() at time zone 'utc') at time zone 'utc')::int as used
       from users u
       left join lateral (select plan from subscriptions where user_id = u.id and status in ${LIVE} order by updated_at desc limit 1) s on true`,
  );
  return rows
    .map((r) => {
      const plan = PLANS[(r.plan as PlanId) ?? 'free'] ?? PLANS.free;
      return { ...r, plan: plan.id, limit: plan.calls, pct: Math.round((r.used / plan.calls) * 100) };
    })
    .filter((r) => r.pct >= 80)
    .sort((a, b) => b.pct - a.pct)
    .slice(0, 10);
}

// ============================================================================
// Users
// ============================================================================
export interface AdminUserRow {
  id: string;
  email: string;
  created_at: Date;
  is_admin: boolean;
  plan: PlanId;
  sub_status: string | null;
  billing_interval: string | null;
  sub_provider: string | null;
  sub_end: Date | null;
  suspended_at: Date | null;
  comp: boolean;
  is_super: boolean;
  conns: { platform: string; status: string; accounts: number; name: string | null }[];
  calls_month: number;
  calls_total: number;
  errors_30: number;
  last_call: Date | null;
  oauth_apps: number;
  link_last_used: Date | null;
  limit: number;
  pct: number;
}

export async function adminUsers(): Promise<AdminUserRow[]> {
  const rows = await query<Omit<AdminUserRow, 'limit' | 'pct' | 'plan' | 'comp' | 'is_super'> & { plan: string | null }>(
    `select u.id, u.email, u.created_at, u.is_admin, u.suspended_at,
            s.plan, s.status as sub_status, s.billing_interval, s.provider as sub_provider, s.current_period_end as sub_end,
            coalesce((select json_agg(json_build_object(
                'platform', c.platform, 'status', c.status, 'name', c.external_account_name,
                'accounts', jsonb_array_length(coalesce(c.metadata->'ad_accounts', '[]'::jsonb))) order by c.platform)
              from connections c where c.user_id = u.id), '[]') as conns,
            coalesce(t.calls_month, 0) as calls_month, coalesce(t.calls_total, 0) as calls_total,
            coalesce(t.errors_30, 0) as errors_30, t.last_call,
            (select count(distinct client_id) from oauth_tokens o where o.user_id = u.id and o.revoked_at is null and o.refresh_expires_at > now())::int as oauth_apps,
            (select max(last_used_at) from mcp_tokens m where m.user_id = u.id) as link_last_used
       from users u
       left join lateral (select plan, status, billing_interval, provider, current_period_end from subscriptions
                           where user_id = u.id and (provider <> 'manual' or status <> 'canceled') order by updated_at desc limit 1) s on true
       left join lateral (
         select count(*) filter (where status <> 'blocked' and created_at >= date_trunc('month', now() at time zone 'utc') at time zone 'utc')::int as calls_month,
                count(*)::int as calls_total,
                count(*) filter (where status = 'error' and created_at > now() - interval '30 days')::int as errors_30,
                max(created_at) as last_call
           from tool_calls where user_id = u.id) t on true
      order by u.created_at desc`,
  );
  return rows.map((r) => {
    const expired = r.sub_provider === 'manual' && r.sub_end && new Date(r.sub_end).getTime() < Date.now();
    const live = r.sub_status && ['active', 'trialing', 'past_due'].includes(r.sub_status) && !expired;
    const plan = (live ? (r.plan as PlanId) : 'free') ?? 'free';
    const limit = PLANS[plan]?.calls ?? PLANS.free.calls;
    return { ...r, plan, comp: Boolean(live && r.sub_provider === 'manual'), is_super: isSuperAdmin(r), limit, pct: Math.round((r.calls_month / limit) * 100) };
  });
}

export async function adminUserDetail(id: string) {
  const user = await one<{ id: string; email: string; created_at: Date; is_admin: boolean; suspended_at: Date | null; suspended_reason: string | null }>(
    'select id, email, created_at, is_admin, suspended_at, suspended_reason from users where id = $1',
    [id],
  );
  if (!user) return null;
  const [subs, connections, links, apps, daily, tools, clients, accounts, recent, events, totals] = await Promise.all([
    query(`select * from subscriptions where user_id = $1 order by updated_at desc`, [id]),
    query<any>(`select id, platform, external_account_id, external_account_name, status, last_error, scopes, token_expires_at, metadata, created_at, updated_at
                  from connections where user_id = $1 order by platform`, [id]),
    query<{ id: string; created_at: Date; last_used_at: Date | null; revoked_at: Date | null }>(
      `select id, created_at, last_used_at, revoked_at from mcp_tokens where user_id = $1 order by created_at desc`, [id]),
    query<{ client_name: string | null; client_id: string; first_at: Date; last_used_at: Date | null; active: boolean }>(
      `select c.info->>'client_name' as client_name, t.client_id, min(t.created_at) as first_at, max(t.last_used_at) as last_used_at,
              bool_or(t.revoked_at is null and t.refresh_expires_at > now()) as active
         from oauth_tokens t join oauth_clients c on c.client_id = t.client_id
        where t.user_id = $1 group by 1, 2 order by max(t.created_at) desc`, [id]),
    query<{ day: string; success: number; error: number; blocked: number }>(
      `select to_char(d.day, 'YYYY-MM-DD') as day,
              count(t.id) filter (where t.status = 'success')::int as success,
              count(t.id) filter (where t.status = 'error')::int as error,
              count(t.id) filter (where t.status = 'blocked')::int as blocked
         from generate_series(current_date - 29, current_date, interval '1 day') d(day)
         left join tool_calls t on t.user_id = $1 and t.created_at >= d.day and t.created_at < d.day + interval '1 day'
        group by d.day order by d.day`, [id]),
    query<{ tool_name: string; calls: number; errors: number }>(
      `select tool_name, count(*)::int as calls, count(*) filter (where status = 'error')::int as errors
         from tool_calls where user_id = $1 and created_at > now() - interval '30 days' group by 1 order by 2 desc limit 10`, [id]),
    query<{ auth_kind: string | null; oauth_client: string | null; client_user_agent: string | null; calls: number }>(
      `select auth_kind, oauth_client, client_user_agent, count(*)::int as calls
         from tool_calls where user_id = $1 and created_at > now() - interval '30 days' group by 1, 2, 3 order by 4 desc limit 50`, [id]),
    query<{ account_id: string; platform: string; calls: number; last_call: Date }>(
      `select account_id, platform, count(*)::int as calls, max(created_at) as last_call
         from tool_calls where user_id = $1 and account_id is not null group by 1, 2 order by 3 desc limit 10`, [id]),
    query<{ id: string; tool_name: string; status: string; duration_ms: number; created_at: Date; error_message: string | null }>(
      `select id::text, tool_name, status, duration_ms, created_at, error_message from tool_calls where user_id = $1 order by created_at desc limit 15`, [id]),
    query<{ event_type: string; received_at: Date; processed: boolean; error: string | null }>(
      `select event_type, received_at, processed, error from billing_events
        where payload->'data'->'custom_data'->>'user_id' = $1 order by received_at desc limit 15`, [id]),
    one<{ total: number; month: number; errors30: number }>(
      `select count(*)::int as total,
              count(*) filter (where status <> 'blocked' and created_at >= date_trunc('month', now() at time zone 'utc') at time zone 'utc')::int as month,
              count(*) filter (where status = 'error' and created_at > now() - interval '30 days')::int as errors30
         from tool_calls where user_id = $1`, [id]),
  ]);
  const byClient = new Map<string, number>();
  for (const c of clients) {
    const n = c.oauth_client || clientName(c.client_user_agent);
    byClient.set(n, (byClient.get(n) ?? 0) + c.calls);
  }
  const live = (subs as any[]).find(
    (s) => ['active', 'trialing', 'past_due'].includes(s.status) && !((s.provider === 'manual' || s.provider === 'dodo_once') && s.current_period_end && new Date(s.current_period_end).getTime() < Date.now()),
  );
  const plan = PLANS[(live?.plan as PlanId) ?? 'free'] ?? PLANS.free;
  return {
    user, plan, comp: live?.provider === 'manual' ? live : null, subs: subs as any[], connections, links, apps, daily, tools, accounts, recent, events,
    totals: totals ?? { total: 0, month: 0, errors30: 0 },
    clients: [...byClient.entries()].map(([client, calls]) => ({ client, calls })).sort((a, b) => b.calls - a.calls),
  };
}

// ============================================================================
// Connections
// ============================================================================
export const adminConnections = () =>
  query<{
    id: string; user_id: string; email: string; platform: string; external_account_name: string | null; status: string;
    last_error: string | null; token_expires_at: Date | null; created_at: Date; updated_at: Date; accounts: number; enabled: number | null;
  }>(
    `select c.id, c.user_id, u.email, c.platform, c.external_account_name, c.status, c.last_error, c.token_expires_at, c.created_at, c.updated_at,
            jsonb_array_length(coalesce(c.metadata->'ad_accounts', '[]'::jsonb))::int as accounts,
            case when jsonb_typeof(c.metadata->'enabled_accounts') = 'array' then jsonb_array_length(c.metadata->'enabled_accounts')::int end as enabled
       from connections c join users u on u.id = c.user_id order by c.updated_at desc`,
  );

// ============================================================================
// Usage
// ============================================================================
export async function adminUsage(days: number) {
  const [tools, platforms, hours, clients, statuses] = await Promise.all([
    query<{ tool_name: string; platform: string | null; calls: number; users: number; errors: number; blocked: number; avg_ms: number; p95: number | null }>(
      `select tool_name, platform, count(*)::int as calls, count(distinct user_id)::int as users,
              count(*) filter (where status = 'error')::int as errors, count(*) filter (where status = 'blocked')::int as blocked,
              avg(duration_ms)::int as avg_ms, percentile_cont(0.95) within group (order by duration_ms)::int as p95
         from tool_calls where created_at > now() - make_interval(days => $1) group by 1, 2 order by 3 desc limit 60`, [days]),
    query<{ platform: string; calls: number; users: number; errors: number }>(
      `select coalesce(platform, 'other') as platform, count(*)::int as calls, count(distinct user_id)::int as users,
              count(*) filter (where status = 'error')::int as errors
         from tool_calls where created_at > now() - make_interval(days => $1) group by 1 order by 2 desc`, [days]),
    query<{ hour: number; calls: number }>(
      `select h.hour, count(t.id)::int as calls from generate_series(0, 23) h(hour)
         left join tool_calls t on extract(hour from t.created_at at time zone 'utc') = h.hour and t.created_at > now() - make_interval(days => $1)
        group by h.hour order by h.hour`, [days]),
    clientBreakdown(days),
    query<{ status: string; calls: number }>(
      `select status, count(*)::int as calls from tool_calls where created_at > now() - make_interval(days => $1) group by 1`, [days]),
  ]);
  return { tools, platforms, hours, clients, statuses };
}

// ============================================================================
// Billing
// ============================================================================
export async function adminBilling() {
  const [subs, events, churn] = await Promise.all([
    query<{ email: string; user_id: string; plan: string; billing_interval: string; status: string; provider: string; current_period_end: Date | null;
            cancel_at_period_end: boolean; provider_subscription_id: string; provider_customer_id: string | null; created_at: Date; updated_at: Date }>(
      `select u.email, s.user_id, s.plan, s.billing_interval, s.status, s.provider, s.current_period_end, s.cancel_at_period_end,
              s.provider_subscription_id, s.provider_customer_id, s.created_at, s.updated_at
         from subscriptions s join users u on u.id = s.user_id order by s.updated_at desc limit 200`,
    ),
    query<{ event_type: string; event_id: string; processed: boolean; error: string | null; received_at: Date; email: string | null }>(
      `select e.event_type, e.event_id, e.processed, e.error, e.received_at, u.email
         from billing_events e left join users u on u.id::text = e.payload->'data'->'custom_data'->>'user_id'
        order by e.received_at desc limit 40`,
    ),
    one<{ canceled30: number; new30: number }>(
      `select count(*) filter (where status = 'canceled' and updated_at > now() - interval '30 days')::int as canceled30,
              count(*) filter (where created_at > now() - interval '30 days')::int as new30 from subscriptions`,
    ),
  ]);
  const live = subs.filter((s) => ['active', 'trialing', 'past_due'].includes(s.status) && s.provider !== 'manual');
  const mrr = Math.round(live.reduce((n, s) => n + monthlyPrice(s.plan, s.billing_interval), 0));
  const byPlan: Record<string, { subs: number; mrr: number }> = {};
  for (const s of live) {
    const e = (byPlan[s.plan] ??= { subs: 0, mrr: 0 });
    e.subs++;
    e.mrr += monthlyPrice(s.plan, s.billing_interval);
  }
  const comped = subs.filter((s) => s.provider === 'manual' && s.status === 'active' && (!s.current_period_end || new Date(s.current_period_end).getTime() > Date.now())).length;
  return { subs, events, mrr, byPlan, live: live.length, comped, churn: churn ?? { canceled30: 0, new30: 0 } };
}

// ============================================================================
// AI apps (OAuth clients)
// ============================================================================
export const adminApps = () =>
  query<{ client_id: string; client_name: string | null; redirect: string | null; created_at: Date; users: number; active_tokens: number; last_used: Date | null; calls30: number }>(
    `select c.client_id, c.info->>'client_name' as client_name, c.info->'redirect_uris'->>0 as redirect, c.created_at,
            count(distinct t.user_id) filter (where t.revoked_at is null and t.refresh_expires_at > now())::int as users,
            count(t.id) filter (where t.revoked_at is null and t.access_expires_at > now())::int as active_tokens,
            max(t.last_used_at) as last_used,
            (select count(*) from tool_calls tc join oauth_tokens ot on ot.id = tc.oauth_token_id
              where ot.client_id = c.client_id and tc.created_at > now() - interval '30 days')::int as calls30
       from oauth_clients c left join oauth_tokens t on t.client_id = c.client_id
      group by c.client_id order by max(t.last_used_at) desc nulls last, c.created_at desc`,
  );

// ============================================================================
// System
// ============================================================================
export async function adminSystem() {
  const [meta, google, db, tables, webhooks, migrations] = await Promise.all([
    metaToolkitEnabled() ? upstreamTools('meta') : null,
    config.enableGoogle && googleToolkitEnabled() ? upstreamTools('google') : null,
    one<{ size: string; now: Date }>(`select pg_size_pretty(pg_database_size(current_database())) as size, now() as now`),
    query<{ table: string; rows: number }>(
      `select relname as table, n_live_tup::int as rows from pg_stat_user_tables order by n_live_tup desc limit 12`,
    ),
    one<{ last: Date | null; failed: number }>(
      `select max(received_at) as last, count(*) filter (where error is not null)::int as failed from billing_events`,
    ),
    query<{ name: string; applied_at: Date }>(`select name, applied_at from schema_migrations order by name`),
  ]);
  return {
    checks: [
      { name: 'Meta login (OAuth app)', ok: metaConfigured(), detail: metaConfigured() ? 'META_APP_ID set' : 'Set META_APP_ID and META_APP_SECRET' },
      { name: 'Meta tools service', ok: Boolean(meta), detail: meta ? `${meta.tools.length} tools on 127.0.0.1:${config.metaTools.port}` : 'Not reachable' },
      { name: 'Google Ads login', ok: !config.enableGoogle || googleConfigured(), detail: config.enableGoogle ? (googleConfigured() ? 'Configured' : 'Missing GOOGLE_CLIENT_ID or GOOGLE_CLIENT_SECRET') : 'Disabled (ENABLE_GOOGLE=false)' },
      { name: 'Google Ads tools service', ok: !config.enableGoogle || Boolean(google), detail: config.enableGoogle ? (google ? `${google.tools.length} tools on 127.0.0.1:${config.googleTools.port}` : 'Not reachable') : 'Disabled' },
      { name: `Billing (${config.billingProvider === 'dodo' ? 'Dodo Payments' : config.billingProvider === 'revenuecat' ? 'RevenueCat' : 'Paddle'})`, ok: billingConfigured(), detail: config.billingProvider === 'dodo' ? (billingConfigured() ? `Dodo ${config.dodo.env}` : 'Set DODO_API_KEY, DODO_WEBHOOK_SECRET and the DODO_PRODUCT_* IDs') : billingConfigured() ? (config.billingProvider === 'revenuecat' ? `Purchase link + webhook set${config.revenuecat.allowSandbox ? ' · sandbox purchases accepted' : ''}` : `Paddle ${config.paddle.env}`) : config.billingProvider === 'revenuecat' ? 'Set REVENUECAT_PURCHASE_LINK_TOKEN, REVENUECAT_SECRET_API_KEY and REVENUECAT_WEBHOOK_AUTH' : 'PADDLE_* keys or price IDs missing' },
      { name: 'Webhooks received', ok: (webhooks?.failed ?? 0) === 0, detail: `${webhooks?.last ? `last ${new Date(webhooks.last).toISOString().slice(0, 16).replace('T', ' ')} UTC` : 'none yet'} · ${webhooks?.failed ?? 0} failed` },
      { name: 'Public URL', ok: config.baseUrl.startsWith('https://'), detail: config.baseUrl },
      { name: 'Environment', ok: true, detail: config.isProd ? 'production' : 'development' },
    ],
    db: db ?? { size: '—', now: new Date() },
    tables,
    migrations,
  };
}
