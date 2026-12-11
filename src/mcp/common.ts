import type { CallToolResult, Tool, ToolAnnotations } from '@modelcontextprotocol/sdk/types.js';
import { z } from 'zod';
import { config } from '../config.js';
import { type Connection, type Platform, getConnection, markNeedsReconnect } from '../repo.js';
import { ProviderError } from '../providers/common.js';

/**
 * Which connector the client added. Each one is its own MCP server URL:
 *   /mcp             → everything (all platforms)
 *   /mcp/meta        → Meta Ads only
 *   /mcp/google-ads  → Google Ads only
 *   /mcp/dv360       → Display & Video 360 only
 */
export type Product = 'all' | 'meta' | 'google-ads' | 'dv360';
export const PRODUCTS = ['meta', 'google-ads', 'dv360'] as const;
export const isProduct = (s: string): s is Exclude<Product, 'all'> => (PRODUCTS as readonly string[]).includes(s);

export interface McpContext {
  userId: string;
  authKind: 'link' | 'oauth';
  /** mcp_tokens.id when the client used the private link / API token. */
  tokenId: string | null;
  /** oauth_tokens.id and the client's registered name when it connected over OAuth. */
  oauthTokenId: string | null;
  oauthClient: string | null;
  userAgent: string | null;
  product: Product;
}

/** Shown to the model when the user must do something (connect, reconnect, upgrade, enable an account). */
export class UserActionRequired extends Error {}
/** Plan limit hit: the call is recorded as "blocked" and doesn't count against the quota. */
export class Blocked extends UserActionRequired {}

export const dashboardUrl = () => `${config.baseUrl}/dashboard`;
export const pricingUrl = () => `${config.baseUrl}/pricing`;

export const textResult = (text: string, isError = false): CallToolResult => ({ ...(isError && { isError: true }), content: [{ type: 'text', text }] });

export async function requireConnection(userId: string, platform: Platform, label: string): Promise<Connection> {
  const conn = await getConnection(userId, platform);
  if (!conn) throw new UserActionRequired(`${label} is not connected for this user. Ask them to connect it at ${dashboardUrl()}`);
  if (conn.status === 'needs_reconnect')
    throw new UserActionRequired(`The ${label} connection has expired or was revoked. Ask the user to reconnect it at ${dashboardUrl()}`);
  return conn;
}

/** Runs a provider call; if the provider says credentials are dead, flag the connection and tell the user. */
export async function withConnection<T>(conn: Connection, label: string, fn: () => Promise<T>): Promise<T> {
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

/** A tool implemented in this process (as opposed to one served by a Python tools helper). */
export interface LocalTool {
  tool: Tool;
  platform: Platform;
  schema: z.ZodObject;
  run: (ctx: McpContext, args: any) => Promise<unknown>;
}

export function localTool(
  name: string,
  platform: Platform,
  meta: { title: string; description: string; annotations?: ToolAnnotations },
  shape: z.ZodRawShape,
  run: LocalTool['run'],
): LocalTool {
  const schema = z.object(shape);
  const { $schema: _ignored, ...inputSchema } = z.toJSONSchema(schema) as Record<string, unknown>;
  const { annotations, ...rest } = meta;
  return {
    platform,
    schema,
    run,
    tool: { name, ...rest, inputSchema: inputSchema as Tool['inputSchema'], annotations: annotations ?? { readOnlyHint: true, openWorldHint: true } },
  };
}
