import { one, query } from './db.js';
import { type Connection, listConnections } from './repo.js';
import { LOG_RETENTION_DAYS, type Plan, type PlanId } from './plans.js';

/**
 * Plan enforcement (monthly call quota, ad-account limit) and the MCP call log ("traces").
 */

// ---------------- Quota ----------------

/** Calls that count against the monthly quota: everything that actually ran (not blocked ones). */
export async function callsThisMonth(userId: string): Promise<number> {
  const row = await one<{ n: number }>(
    `select count(*)::int as n from tool_calls
      where user_id = $1 and status <> 'blocked' and created_at >= date_trunc('month', now() at time zone 'utc') at time zone 'utc'`,
    [userId],
  );
  return row?.n ?? 0;
}

// ---------------- Ad-account limit ----------------

/** "act_123", "123", "123-456-7890" → digits only, so Meta, Google Ads and DV360 IDs compare cleanly. */
export const normaliseAccountId = (id: unknown) => String(id ?? '').replace(/^act_/i, '').replace(/\D/g, '');

const ACCOUNT_ARG_KEYS = ['ad_account_id', 'account_id', 'customer_id', 'advertiser_id', 'ad_account_ids', 'account_ids', 'customer_ids', 'advertiser_ids'];

/** Ad accounts a tool call names in its arguments (top level only; that's where both toolkits put them). */
export function accountsInArgs(args: Record<string, unknown>): string[] {
  const out: string[] = [];
  for (const k of ACCOUNT_ARG_KEYS) {
    const v = args[k];
    for (const item of Array.isArray(v) ? v : v === undefined || v === null || v === '' ? [] : [v]) {
      const n = normaliseAccountId(item);
      if (n) out.push(n);
    }
  }
  return [...new Set(out)];
}

export interface AccountRow {
  platform: 'meta' | 'google' | 'dv360';
  id: string;
  name: string;
  currency?: string;
  status?: string;
  business?: string;
  enabled: boolean;
}

/**
 * All ad accounts across the user's connections, with which ones the AI may use.
 * If the user never chose, the first `plan.accounts` accounts are enabled (Meta first, then Google Ads, then DV360).
 */
export async function accountsFor(userId: string, plan: Plan, conns?: Connection[]): Promise<AccountRow[]> {
  const connections = conns ?? (await listConnections(userId));
  const rows: AccountRow[] = [];
  for (const platform of ['meta', 'google', 'dv360'] as const) {
    const c = connections.find((x) => x.platform === platform);
    if (!c) continue;
    const chosen = Array.isArray((c.metadata as any).enabled_accounts) ? new Set<string>((c.metadata as any).enabled_accounts) : null;
    for (const a of c.metadata.ad_accounts ?? []) {
      const id = normaliseAccountId(a.id);
      rows.push({ platform, id, name: a.name, currency: a.currency, status: a.status, business: a.business, enabled: chosen ? chosen.has(id) : false });
    }
  }
  const anyChoice = connections.some((c) => Array.isArray((c.metadata as any).enabled_accounts));
  if (!anyChoice) rows.slice(0, plan.accounts).forEach((r) => (r.enabled = true));
  // Never more than the plan allows, even after a downgrade: keep the first ones.
  let n = 0;
  for (const r of rows) if (r.enabled && ++n > plan.accounts) r.enabled = false;
  return rows;
}

/** Saves the user's choice of enabled accounts (already validated against the plan limit). */
export async function saveEnabledAccounts(userId: string, enabled: string[]) {
  const set = new Set(enabled.map(normaliseAccountId));
  for (const c of await listConnections(userId)) {
    const ids = (c.metadata.ad_accounts ?? []).map((a) => normaliseAccountId(a.id)).filter((id) => set.has(id));
    await query('update connections set metadata = metadata || $2::jsonb, updated_at = now() where id = $1', [
      c.id,
      JSON.stringify({ enabled_accounts: ids }),
    ]);
  }
}

// ---------------- Call log ----------------

const MAX_RESPONSE_CHARS = 20_000;
const SECRET_RE = /(access_token|appsecret_proof|refresh_token|client_secret|developer[-_]token|authorization)("?\s*[:=]\s*"?)([^"&\s,}]+)/gi;
const TOKENISH_RE = /\b(EAA[A-Za-z0-9]{20,}|ya29\.[\w-]{20,}|1\/\/[\w-]{20,})/g;

/** Removes token-looking values before anything is written to the log. */
export function scrub(text: string): string {
  return text.replace(SECRET_RE, '$1$2***redacted***').replace(TOKENISH_RE, '***redacted***');
}

/** What we keep of a tool response: parsed JSON when small enough, else a truncated text preview. */
export function responseForLog(content: unknown): { body: unknown; bytes: number } {
  const text = scrub(
    (Array.isArray(content) ? content : [])
      .map((c: any) => (c?.type === 'text' ? c.text : `[${c?.type ?? 'content'}]`))
      .join('\n'),
  );
  const bytes = Buffer.byteLength(text);
  if (text.length > MAX_RESPONSE_CHARS) return { body: { truncated: true, chars: text.length, text: text.slice(0, MAX_RESPONSE_CHARS) }, bytes };
  try {
    return { body: JSON.parse(text), bytes };
  } catch {
    return { body: { text }, bytes };
  }
}

export interface CallLogFilters {
  platform?: string;
  status?: string;
  tool?: string;
  q?: string;
  page?: number;
}

export interface CallLogRow {
  id: string;
  user_email?: string;
  tool_name: string;
  platform: string | null;
  status: 'success' | 'error' | 'blocked';
  duration_ms: number | null;
  error_message: string | null;
  account_id: string | null;
  auth_kind: string | null;
  oauth_client: string | null;
  client_user_agent: string | null;
  upstream_count: number;
  created_at: Date;
}

const PAGE_SIZE = 50;

/** Paginated call log. `userId` null = all users (admin). `retentionDays` hides older rows. */
export async function listCalls(userId: string | null, f: CallLogFilters, retentionDays: number) {
  const where: string[] = [`t.created_at > now() - make_interval(days => $1)`];
  const params: unknown[] = [retentionDays];
  const add = (sql: string, v: unknown) => {
    params.push(v);
    where.push(sql.replace('?', `$${params.length}`));
  };
  if (userId) add('t.user_id = ?', userId);
  if (f.platform) add('t.platform = ?', f.platform);
  if (f.status) add('t.status = ?', f.status);
  if (f.tool) add('t.tool_name = ?', f.tool);
  if (f.q) {
    params.push(`%${f.q}%`);
    const p = `$${params.length}`;
    where.push(`(t.tool_name ilike ${p} or t.error_message ilike ${p} or t.account_id ilike ${p} or u.email ilike ${p})`);
  }
  const page = Math.max(1, f.page ?? 1);
  const sqlWhere = where.join(' and ');
  const [rows, total] = await Promise.all([
    query<CallLogRow>(
      `select t.id::text, u.email as user_email, t.tool_name, t.platform, t.status, t.duration_ms, t.error_message, t.account_id,
              t.auth_kind, t.oauth_client, t.client_user_agent, coalesce(jsonb_array_length(t.upstream_calls), 0)::int as upstream_count, t.created_at
         from tool_calls t left join users u on u.id = t.user_id
        where ${sqlWhere} order by t.created_at desc limit ${PAGE_SIZE} offset ${(page - 1) * PAGE_SIZE}`,
      params,
    ),
    one<{ n: number }>(`select count(*)::int as n from tool_calls t left join users u on u.id = t.user_id where ${sqlWhere}`, params),
  ]);
  return { rows, total: total?.n ?? 0, page, pages: Math.max(1, Math.ceil((total?.n ?? 0) / PAGE_SIZE)) };
}

export interface CallDetail extends CallLogRow {
  arguments: unknown;
  response_body: unknown;
  upstream_calls: unknown[] | null;
  response_bytes: number | null;
  request_id: string | null;
}

export const getCall = (id: string, userId: string | null) =>
  one<CallDetail>(
    `select t.id::text, u.email as user_email, t.tool_name, t.platform, t.status, t.duration_ms, t.error_message, t.account_id,
            t.auth_kind, t.oauth_client, t.client_user_agent, coalesce(jsonb_array_length(t.upstream_calls), 0)::int as upstream_count,
            t.created_at, t.arguments, t.response_body, t.upstream_calls, t.response_bytes, t.request_id
       from tool_calls t left join users u on u.id = t.user_id
      where t.id = $1 ${userId ? 'and t.user_id = $2' : ''}`,
    userId ? [id, userId] : [id],
  );

export const toolNamesUsed = (userId: string | null) =>
  query<{ tool_name: string }>(
    `select distinct tool_name from tool_calls ${userId ? 'where user_id = $1' : ''} order by tool_name`,
    userId ? [userId] : [],
  ).then((r) => r.map((x) => x.tool_name));

/** Summary numbers for the call-log header. */
export async function callStats(userId: string | null, retentionDays: number) {
  const params: unknown[] = [retentionDays];
  if (userId) params.push(userId);
  const scope = `created_at > now() - make_interval(days => $1) ${userId ? 'and user_id = $2' : ''}`;
  const [totals, byPlatform, topTools] = await Promise.all([
    one<{ total: number; errors: number; blocked: number; last24: number; p50: number | null; p95: number | null }>(
      `select count(*)::int as total, count(*) filter (where status = 'error')::int as errors,
              count(*) filter (where status = 'blocked')::int as blocked,
              count(*) filter (where created_at > now() - interval '24 hours')::int as last24,
              percentile_cont(0.5) within group (order by duration_ms)::int as p50,
              percentile_cont(0.95) within group (order by duration_ms)::int as p95
         from tool_calls where ${scope}`,
      params,
    ),
    query<{ platform: string; calls: number }>(
      `select coalesce(platform, 'other') as platform, count(*)::int as calls from tool_calls where ${scope} group by 1 order by 2 desc`,
      params,
    ),
    query<{ tool_name: string; calls: number; errors: number; avg_ms: number }>(
      `select tool_name, count(*)::int as calls, count(*) filter (where status = 'error')::int as errors, avg(duration_ms)::int as avg_ms
         from tool_calls where ${scope} group by 1 order by 2 desc limit 10`,
      params,
    ),
  ]);
  return { ...(totals ?? { total: 0, errors: 0, blocked: 0, last24: 0, p50: null, p95: null }), byPlatform, topTools };
}

export const retentionFor = (plan: PlanId) => LOG_RETENTION_DAYS[plan];

/** Deletes log rows older than the longest retention (run daily). */
export const purgeOldCalls = () => query(`delete from tool_calls where created_at < now() - interval '400 days'`);
