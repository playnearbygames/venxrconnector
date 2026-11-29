import { Server } from '@modelcontextprotocol/sdk/server/index.js';
import { CallToolRequestSchema, ListToolsRequestSchema, type CallToolResult, type Tool } from '@modelcontextprotocol/sdk/types.js';
import { z } from 'zod';
import { config, metaToolkitEnabled } from '../config.js';
import { decrypt } from '../crypto.js';
import {
  type Connection,
  type Platform,
  getConnection,
  markNeedsReconnect,
  recordToolCall,
} from '../repo.js';
import { ProviderError } from '../providers/common.js';
import { metaGetCampaigns } from '../providers/meta.js';
import { googleGetCampaigns } from '../providers/google.js';
import { googleAccessToken } from '../connections.js';
import { UpstreamUnavailable, callUpstreamTool, upstreamTools } from './metaUpstream.js';

export interface McpContext {
  userId: string;
  tokenId: string;
  userAgent: string | null;
}

/** Shown to the model when the user hasn't connected (or must reconnect) a platform. */
class UserActionRequired extends Error {}

const dashboardUrl = () => `${config.baseUrl}/dashboard`;

// ============================================================================
// Tracking
// ============================================================================

/** Tool arguments as stored in tool_calls: long strings (e.g. base64 image uploads) are cut down. */
function argsForLog(args: unknown): unknown {
  if (typeof args === 'string') return args.length > 500 ? `${args.slice(0, 80)}… [${args.length} chars]` : args;
  if (Array.isArray(args)) return args.slice(0, 200).map(argsForLog);
  if (args && typeof args === 'object') return Object.fromEntries(Object.entries(args).map(([k, v]) => [k, argsForLog(v)]));
  return args;
}

const textResult = (text: string, isError = false): CallToolResult => ({ ...(isError && { isError: true }), content: [{ type: 'text', text }] });

/**
 * Runs a tool call and records it in `tool_calls` (success/error, duration, args). Errors come back to
 * the model as readable tool errors instead of protocol failures.
 * `fn` returns either plain data (local tools) or a finished result plus its error, if any (proxied tools).
 */
async function tracked(
  ctx: McpContext,
  toolName: string,
  platform: Platform,
  args: unknown,
  fn: () => Promise<{ result: CallToolResult; error: string | null } | { data: unknown }>,
): Promise<CallToolResult> {
  const started = Date.now();
  let result: CallToolResult;
  let errorMessage: string | null = null;
  try {
    const out = await fn();
    if ('data' in out) result = textResult(JSON.stringify(out.data, null, 2));
    else ({ result, error: errorMessage } = out);
  } catch (err) {
    errorMessage = (err as Error).message;
    result = textResult(errorMessage, true);
    if (!(err instanceof UserActionRequired) && !(err instanceof ProviderError) && !(err instanceof UpstreamUnavailable))
      console.error(`[mcp] ${toolName}`, err);
  }
  await recordToolCall({
    userId: ctx.userId,
    tokenId: ctx.tokenId,
    toolName,
    platform,
    status: errorMessage ? 'error' : 'success',
    durationMs: Date.now() - started,
    errorMessage: errorMessage?.slice(0, 2000) ?? null,
    args: argsForLog(args),
    userAgent: ctx.userAgent,
  }).catch((e) => console.error('[mcp] failed to record tool call', e));
  return result;
}

// ============================================================================
// Connections
// ============================================================================

async function requireConnection(userId: string, platform: Platform, label: string): Promise<Connection> {
  const conn = await getConnection(userId, platform);
  if (!conn) throw new UserActionRequired(`${label} is not connected for this user. Ask them to connect it at ${dashboardUrl()}`);
  if (conn.status === 'needs_reconnect')
    throw new UserActionRequired(`The ${label} connection has expired or was revoked. Ask the user to reconnect it at ${dashboardUrl()}`);
  return conn;
}

/** Runs a provider call; if the provider says credentials are dead, flag the connection and tell the user. */
async function withConnection<T>(conn: Connection, label: string, fn: () => Promise<T>): Promise<T> {
  try {
    return await fn();
  } catch (err) {
    if (err instanceof ProviderError && err.reconnect) {
      await markNeedsReconnect(conn.id, err.message);
      throw new UserActionRequired(`${err.message}\nThe ${label} connection needs to be reconnected at ${dashboardUrl()}`);
    }
    throw err;
  }
}

async function metaToken(conn: Connection): Promise<string> {
  if (conn.token_expires_at && conn.token_expires_at.getTime() < Date.now()) {
    await markNeedsReconnect(conn.id, 'Meta token expired');
    throw new UserActionRequired(`The Meta connection expired. Ask the user to reconnect it at ${dashboardUrl()}`);
  }
  return decrypt(conn.access_token_enc);
}

// ============================================================================
// Built-in tools (used when the Meta tools service is off or unreachable, plus Google)
// ============================================================================

interface LocalTool {
  tool: Tool;
  platform: Platform;
  schema: z.ZodObject;
  run: (ctx: McpContext, args: any) => Promise<unknown>;
}

function localTool(
  name: string,
  platform: Platform,
  meta: { title: string; description: string },
  shape: z.ZodRawShape,
  run: LocalTool['run'],
): LocalTool {
  const schema = z.object(shape);
  const { $schema: _ignored, ...inputSchema } = z.toJSONSchema(schema) as Record<string, unknown>;
  return {
    platform,
    schema,
    run,
    tool: {
      name,
      ...meta,
      inputSchema: inputSchema as Tool['inputSchema'],
      annotations: { readOnlyHint: true, openWorldHint: true },
    },
  };
}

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

/** Meta tools come from the Meta tools service when it's configured and reachable, else the built-in one. */
async function catalog() {
  const upstream = metaToolkitEnabled() ? await upstreamTools() : null;
  const local: LocalTool[] = [...(upstream ? [] : [META_CAMPAIGNS]), ...(config.enableGoogle ? [GOOGLE_CAMPAIGNS] : [])];
  return { upstream, local };
}

const INSTRUCTIONS_TOOLKIT =
  "Tools for the user's connected Meta (Facebook/Instagram) ad accounts: list accounts, campaigns, ad sets, ads and creatives; " +
  'read performance insights; search targeting; and create or update campaigns, ad sets, ads, creatives and budgets. ' +
  'Create/update tools change live ads and can spend money: confirm the exact change with the user before calling one. ' +
  'If a tool returns error "account_not_granted", tell the user; do not retry with another account.';

export function buildMcpServer(ctx: McpContext): Server {
  const toolkit = metaToolkitEnabled();
  const server = new Server(
    { name: 'venxr-ads', version: '1.1.0' },
    {
      capabilities: { tools: {} },
      instructions: toolkit
        ? INSTRUCTIONS_TOOLKIT + (config.enableGoogle ? ' Use google_ads_get_campaigns for Google Ads.' : '')
        : config.enableGoogle
          ? "Read-only access to the user's connected ad accounts. Use meta_get_campaigns for Facebook/Instagram (Meta) ads and google_ads_get_campaigns for Google Ads."
          : "Read-only access to the user's connected Meta (Facebook/Instagram) ad accounts. Use meta_get_campaigns to list their campaigns.",
    },
  );

  server.setRequestHandler(ListToolsRequestSchema, async () => {
    const { upstream, local } = await catalog();
    return { tools: [...(upstream?.tools ?? []), ...local.map((t) => t.tool)] };
  });

  server.setRequestHandler(CallToolRequestSchema, async (req) => {
    const name = req.params.name;
    const args = (req.params.arguments ?? {}) as Record<string, unknown>;
    const { upstream, local } = await catalog();

    const own = local.find((t) => t.tool.name === name);
    if (own) {
      return tracked(ctx, name, own.platform, args, async () => {
        const parsed = own.schema.safeParse(args);
        if (!parsed.success) throw new UserActionRequired(`Invalid arguments: ${z.prettifyError(parsed.error)}`);
        return { data: await own.run(ctx, parsed.data) };
      });
    }

    if (upstream?.names.has(name)) {
      return tracked(ctx, name, 'meta', args, async () => {
        const conn = await requireConnection(ctx.userId, 'meta', 'Meta Ads');
        const out = await callUpstreamTool(name, args, { metaToken: await metaToken(conn) });
        if (out.reconnect) {
          await markNeedsReconnect(conn.id, out.error ?? 'Meta token rejected');
          return { result: textResult(`${out.error}\nThe Meta Ads connection needs to be reconnected at ${dashboardUrl()}`, true), error: out.error };
        }
        return out;
      });
    }

    if (toolkit && !upstream && name.startsWith('meta_'))
      return textResult('The Meta tools service is temporarily unavailable. Try again in a minute.', true);
    return textResult(`Unknown tool: ${name}`, true);
  });

  return server;
}
