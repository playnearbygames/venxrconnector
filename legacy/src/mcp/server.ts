import { randomUUID } from 'node:crypto';
import { Server } from '@modelcontextprotocol/sdk/server/index.js';
import { CallToolRequestSchema, ListToolsRequestSchema, type CallToolResult, type Tool } from '@modelcontextprotocol/sdk/types.js';
import { z } from 'zod';
import { config, googleToolkitEnabled, metaToolkitEnabled } from '../config.js';
import { decrypt } from '../crypto.js';
import { type Connection, type Platform, markNeedsReconnect, recordToolCall } from '../repo.js';
import { ProviderError } from '../providers/common.js';
import { metaGetCampaigns } from '../providers/meta.js';
import { googleGetCampaigns } from '../providers/google.js';
import { googleAccessToken } from '../connections.js';
import { planFor } from '../billing.js';
import { accountsFor, accountsInArgs, callsThisMonth, normaliseAccountId, responseForLog, scrub } from '../usage.js';
import { type HelperPlatform, UpstreamUnavailable, callUpstreamTool, upstreamTools } from './metaUpstream.js';
import {
  Blocked,
  type LocalTool,
  type McpContext,
  type Product,
  UserActionRequired,
  dashboardUrl,
  localTool,
  pricingUrl,
  requireConnection,
  textResult,
  withConnection,
} from './common.js';
import { DV360_TOOLS } from './dv360Tools.js';

export type { McpContext, Product } from './common.js';

// ============================================================================
// Tracking
// ============================================================================

/** Tool arguments as stored in tool_calls: long strings (e.g. base64 uploads) are cut down, secrets scrubbed. */
function argsForLog(args: unknown): unknown {
  if (typeof args === 'string') return args.length > 500 ? `${args.slice(0, 80)}… [${args.length} chars]` : scrub(args);
  if (Array.isArray(args)) return args.slice(0, 200).map(argsForLog);
  if (args && typeof args === 'object') return Object.fromEntries(Object.entries(args).map(([k, v]) => [k, argsForLog(v)]));
  return args;
}

type Outcome = { result: CallToolResult; error: string | null; upstreamCalls?: unknown[] | null } | { data: unknown };

/**
 * Runs a tool call through the plan checks and records it in `tool_calls`: who, which client, which ad
 * account, arguments, response (truncated, scrubbed), the platform API calls it made, duration and outcome.
 * Errors come back to the model as readable tool errors instead of protocol failures.
 */
async function tracked(ctx: McpContext, toolName: string, platform: Platform, args: Record<string, unknown>, fn: () => Promise<Outcome>): Promise<CallToolResult> {
  const started = Date.now();
  const requestId = randomUUID();
  const accounts = accountsInArgs(args);
  let result: CallToolResult;
  let errorMessage: string | null = null;
  let upstreamCalls: unknown[] | null = null;
  let blocked = false;
  try {
    await enforcePlan(ctx.userId, accounts);
    const out = await fn();
    if ('data' in out) result = textResult(JSON.stringify(out.data, null, 2));
    else ({ result, error: errorMessage } = out), (upstreamCalls = out.upstreamCalls ?? null);
    // The AI only ever sees the ad accounts the user ticked: list results drop the others.
    if (!errorMessage) result = await hideDisabledAccounts(ctx.userId, result);
  } catch (err) {
    blocked = err instanceof Blocked;
    errorMessage = (err as Error).message;
    result = textResult(errorMessage, true);
    if (!(err instanceof UserActionRequired) && !(err instanceof ProviderError) && !(err instanceof UpstreamUnavailable))
      console.error(`[mcp] ${toolName}`, err);
  }
  const { body, bytes } = responseForLog(result.content);
  await recordToolCall({
    userId: ctx.userId,
    tokenId: ctx.tokenId,
    oauthTokenId: ctx.oauthTokenId,
    oauthClient: ctx.oauthClient,
    authKind: ctx.authKind,
    requestId,
    toolName,
    platform,
    status: blocked ? 'blocked' : errorMessage ? 'error' : 'success',
    durationMs: Date.now() - started,
    errorMessage: errorMessage ? scrub(errorMessage).slice(0, 2000) : null,
    args: argsForLog(args),
    userAgent: ctx.userAgent,
    accountId: accounts[0] ?? null,
    responseBody: body,
    responseBytes: bytes,
    upstreamCalls,
  }).catch((e) => console.error('[mcp] failed to record tool call', e));
  return result;
}

/**
 * Removes every ad account the user has not enabled (and anything that belongs to one) from a tool
 * result, so account lists only show the ticked accounts and the AI never tries the others.
 *
 * In any JSON array, an object is matched by the first of account_id / customer_id / id that it has
 * (a campaign carries account_id, an account itself only id); it is dropped when that ID is one of
 * the user's connected accounts that is not enabled. Objects keyed by account ID (bulk tools) lose
 * those keys. IDs that aren't ad accounts (pages, interests, campaigns of enabled accounts) are kept.
 * Counters next to a filtered list are kept in step, and a note says how many accounts were held back.
 */
async function hideDisabledAccounts(userId: string, result: CallToolResult): Promise<CallToolResult> {
  const { plan } = await planFor(userId);
  const rows = await accountsFor(userId, plan);
  const hidden = new Set(rows.filter((r) => !r.enabled).map((r) => r.id));
  if (!hidden.size) return result;

  const removed = new Set<string>();
  const isHidden = (v: unknown) => {
    const id = normaliseAccountId(v);
    if (id && hidden.has(id)) return removed.add(id), true;
    return false;
  };
  const ownerOf = (o: Record<string, unknown>) => {
    for (const k of ['account_id', 'customer_id', 'advertiser_id', 'id']) if (o[k] !== undefined && o[k] !== null && o[k] !== '') return o[k];
    return undefined;
  };
  const walk = (node: unknown): unknown => {
    if (Array.isArray(node))
      return node.filter((item) => !(item && typeof item === 'object' && !Array.isArray(item) && isHidden(ownerOf(item as Record<string, unknown>)))).map(walk);
    if (node && typeof node === 'object') {
      const out: Record<string, unknown> = {};
      for (const [k, v] of Object.entries(node)) {
        if (/^(act_)?\d{6,}$|^\d{3}-\d{3}-\d{4}$/.test(k) && isHidden(k)) continue; // bulk result keyed by account
        out[k] = walk(v);
      }
      for (const [k, v] of Object.entries(out))
        if (Array.isArray(v) && Array.isArray((node as Record<string, unknown>)[k]) && v.length !== ((node as Record<string, unknown>)[k] as unknown[]).length)
          for (const counter of ['total_fetched', 'count', 'total']) if (typeof out[counter] === 'number') out[counter] = v.length;
      return out;
    }
    return node;
  };

  const content = result.content.map((c) => {
    if (c.type !== 'text') return c;
    let parsed: unknown;
    try {
      parsed = JSON.parse(c.text);
    } catch {
      return c;
    }
    const before = removed.size;
    const filtered = walk(parsed);
    if (removed.size === before) return c;
    return { ...c, text: JSON.stringify(filtered, null, 2) };
  });
  if (!removed.size) return result;

  const note =
    `${removed.size} more ad account${removed.size === 1 ? ' is' : 's are'} connected but not enabled for AI access ` +
    `(the ${plan.name} plan allows ${plan.accounts}). Only enabled accounts are shown. ` +
    `If the user asks about another account, tell them to enable it at ${dashboardUrl()}/accounts.`;
  return { ...result, content: [...content, { type: 'text', text: note }] };
}

/** Monthly call quota and ad-account limit for the user's plan. */
async function enforcePlan(userId: string, accounts: string[]) {
  const { plan } = await planFor(userId);
  const used = await callsThisMonth(userId);
  if (used >= plan.calls)
    throw new Blocked(
      `Monthly limit reached: ${plan.name} plan includes ${plan.calls.toLocaleString()} tool calls per month and ${used.toLocaleString()} have been used. ` +
        `Tell the user they can upgrade at ${pricingUrl()} (the limit resets on the 1st of the month, UTC).`,
    );
  if (!accounts.length) return;
  const rows = await accountsFor(userId, plan);
  const enabled = new Set(rows.filter((r) => r.enabled).map((r) => r.id));
  const known = new Set(rows.map((r) => r.id));
  const off = accounts.filter((a) => known.has(a) && !enabled.has(a));
  if (off.length)
    throw new Blocked(
      `Ad account ${off.join(', ')} is not enabled for AI access. The ${plan.name} plan allows ${plan.accounts} ad account${plan.accounts === 1 ? '' : 's'}. ` +
        `Tell the user to enable it at ${dashboardUrl()}/accounts or upgrade at ${pricingUrl()}.`,
    );
}

// ============================================================================
// Connections
// ============================================================================

async function metaToken(conn: Connection): Promise<string> {
  if (conn.token_expires_at && conn.token_expires_at.getTime() < Date.now()) {
    await markNeedsReconnect(conn.id, 'Meta token expired');
    throw new UserActionRequired(`The Meta connection expired. Ask the user to reconnect it at ${dashboardUrl()}`);
  }
  return decrypt(conn.access_token_enc);
}

/** The Google tools helper builds its own client from the user's refresh token. */
async function googleRefreshToken(conn: Connection): Promise<string> {
  if (!conn.refresh_token_enc) {
    await markNeedsReconnect(conn.id, 'No Google refresh token stored');
    throw new UserActionRequired(`The Google Ads connection needs to be reconnected at ${dashboardUrl()}`);
  }
  return decrypt(conn.refresh_token_enc);
}

const PLATFORM_LABEL: Record<HelperPlatform, string> = { meta: 'Meta Ads', google: 'Google Ads' };

// ============================================================================
// Built-in fallback tools (used when a tools helper is off or unreachable)
// ============================================================================

const META_CAMPAIGNS = localTool(
  'meta_get_campaigns',
  'meta',
  {
    title: 'Get Meta Ads campaigns',
    description:
      "Lists campaigns from the user's connected Meta (Facebook/Instagram) ad accounts. With no arguments, returns campaigns for every ad account the user can access, grouped by account.",
  },
  {
    ad_account_id: z.string().optional().describe('Limit to one ad account, e.g. "act_1234567890" or "1234567890".'),
    effective_status: z
      .array(z.enum(['ACTIVE', 'PAUSED', 'DELETED', 'ARCHIVED', 'IN_PROCESS', 'WITH_ISSUES', 'CAMPAIGN_PAUSED']))
      .optional()
      .describe('Only return campaigns with these effective statuses.'),
    max_accounts: z.number().int().min(1).max(200).optional().describe('Max ad accounts to scan (default 50).'),
    max_campaigns_per_account: z.number().int().min(1).max(2000).optional().describe('Default 500.'),
  },
  async (ctx, args) => {
    const conn = await requireConnection(ctx.userId, 'meta', 'Meta Ads');
    const token = await metaToken(conn);
    return withConnection(conn, 'Meta Ads', () =>
      metaGetCampaigns(token, {
        adAccountId: args.ad_account_id,
        effectiveStatus: args.effective_status,
        maxAccounts: args.max_accounts ?? 50,
        maxCampaignsPerAccount: args.max_campaigns_per_account ?? 500,
      }),
    );
  },
);

const GOOGLE_CAMPAIGNS = localTool(
  'google_ads_get_campaigns',
  'google',
  {
    title: 'Get Google Ads campaigns',
    description:
      "Lists campaigns from the user's connected Google Ads accounts, including client accounts under manager (MCC) accounts. With no arguments, returns campaigns for every reachable account, grouped by account. Removed campaigns are excluded unless include_removed is true.",
  },
  {
    customer_id: z.string().optional().describe('Limit to one Google Ads customer ID, e.g. "123-456-7890".'),
    login_customer_id: z.string().optional().describe('Manager (MCC) ID to access customer_id through. Usually auto-detected.'),
    include_removed: z.boolean().optional().describe('Include REMOVED campaigns (default false).'),
    max_accounts: z.number().int().min(1).max(200).optional().describe('Max accounts to scan (default 50).'),
    max_campaigns_per_account: z.number().int().min(1).max(10000).optional().describe('Default 1000.'),
  },
  async (ctx, args) => {
    const conn = await requireConnection(ctx.userId, 'google', 'Google Ads');
    return withConnection(conn, 'Google Ads', async () =>
      googleGetCampaigns(await googleAccessToken(conn), {
        customerId: args.customer_id,
        loginCustomerId: args.login_customer_id,
        includeRemoved: args.include_removed ?? false,
        maxAccounts: args.max_accounts ?? 50,
        maxCampaignsPerAccount: args.max_campaigns_per_account ?? 1000,
      }),
    );
  },
);

// ============================================================================
// Server
// ============================================================================

type Upstream = { platform: HelperPlatform; tools: Tool[]; names: Set<string> };

/** Which platforms a connector serves. */
const SERVES: Record<Product, { meta: boolean; google: boolean; dv360: boolean }> = {
  all: { meta: true, google: true, dv360: true },
  meta: { meta: true, google: false, dv360: false },
  'google-ads': { meta: false, google: true, dv360: false },
  dv360: { meta: false, google: false, dv360: true },
};

/**
 * The tools of one connector. Meta and Google Ads tools come from the helpers when they're reachable
 * (otherwise each falls back to its built-in tool); DV360 tools run in this process.
 */
async function catalog(product: Product) {
  const s = SERVES[product];
  const [meta, google] = await Promise.all([
    s.meta && metaToolkitEnabled() ? upstreamTools('meta') : null,
    s.google && config.enableGoogle && googleToolkitEnabled() ? upstreamTools('google') : null,
  ]);
  const upstreams: Upstream[] = [];
  if (meta) upstreams.push({ platform: 'meta', ...meta });
  if (google) upstreams.push({ platform: 'google', ...google });
  const local: LocalTool[] = [
    ...(s.meta && !meta ? [META_CAMPAIGNS] : []),
    ...(s.google && config.enableGoogle && !google ? [GOOGLE_CAMPAIGNS] : []),
    ...(s.dv360 && config.enableDv360 ? DV360_TOOLS : []),
  ];
  return { upstreams, local };
}

const SAFETY =
  'Create/update/pause/remove tools change live ads and can spend money: always confirm the exact change with the user before calling one, ' +
  'and create new campaigns paused unless the user explicitly asks otherwise. If a tool says an account is not enabled or a limit was reached, ' +
  'tell the user exactly what it says; do not retry with another account.';

const SCOPE: Record<Product, { name: string; about: string }> = {
  all: {
    name: 'venxr-ads',
    about:
      "Tools for the user's connected ad platforms (Meta: Facebook/Instagram, Google Ads and Display & Video 360, whichever are connected): list accounts, campaigns, " +
      'ad sets / ad groups / insertion orders / line items, ads, creatives, keywords and audiences; read performance; and create or update campaigns, ads and budgets. ',
  },
  meta: {
    name: 'venxr-meta-ads',
    about: "Tools for the user's Meta (Facebook/Instagram) ad accounts: accounts, campaigns, ad sets, ads, creatives, audiences, insights, and campaign changes. ",
  },
  'google-ads': {
    name: 'venxr-google-ads',
    about: "Tools for the user's Google Ads accounts (including manager/MCC client accounts): campaigns, ad groups, ads, keywords, GAQL reports, and campaign changes. ",
  },
  dv360: {
    name: 'venxr-dv360',
    about:
      "Tools for the user's Display & Video 360 (DV360) advertisers: partners, advertisers, campaigns, insertion orders, line items with targeting, creatives, " +
      'YouTube ad groups, Bid Manager performance reports, and pausing/activating or changing line item budgets and bids. Start with dv360_list_advertisers. ',
  },
};

export function buildMcpServer(ctx: McpContext): Server {
  const scope = SCOPE[ctx.product];
  const server = new Server({ name: scope.name, version: '2.1.0' }, { capabilities: { tools: {} }, instructions: scope.about + SAFETY });

  server.setRequestHandler(ListToolsRequestSchema, async () => {
    const { upstreams, local } = await catalog(ctx.product);
    return { tools: [...upstreams.flatMap((u) => u.tools), ...local.map((t) => t.tool)] };
  });

  server.setRequestHandler(CallToolRequestSchema, async (req) => {
    const name = req.params.name;
    const args = (req.params.arguments ?? {}) as Record<string, unknown>;
    const { upstreams, local } = await catalog(ctx.product);

    const own = local.find((t) => t.tool.name === name);
    if (own) {
      return tracked(ctx, name, own.platform, args, async () => {
        const parsed = own.schema.safeParse(args);
        if (!parsed.success) throw new UserActionRequired(`Invalid arguments: ${z.prettifyError(parsed.error)}`);
        return { data: await own.run(ctx, parsed.data) };
      });
    }

    const up = upstreams.find((u) => u.names.has(name));
    if (up) {
      const label = PLATFORM_LABEL[up.platform];
      return tracked(ctx, name, up.platform, args, async () => {
        const conn = await requireConnection(ctx.userId, up.platform, label);
        const token = up.platform === 'meta' ? await metaToken(conn) : await googleRefreshToken(conn);
        const out = await callUpstreamTool(up.platform, name, args, token);
        if (out.reconnect) {
          await markNeedsReconnect(conn.id, out.error ?? `${label} token rejected`);
          return {
            result: textResult(`${out.error}\nThe ${label} connection needs to be reconnected at ${dashboardUrl()}`, true),
            error: out.error,
            upstreamCalls: out.upstreamCalls,
          };
        }
        return out;
      });
    }

    if (name.startsWith('meta_') || name.startsWith('google_ads_') || name.startsWith('dv360_'))
      return textResult(
        ctx.product === 'all'
          ? 'That tool is temporarily unavailable. Try again in a minute.'
          : `That tool is not part of this connector (${scope.name}) or is temporarily unavailable.`,
        true,
      );
    return textResult(`Unknown tool: ${name}`, true);
  });

  return server;
}
