import type { CallToolResult, Tool } from '@modelcontextprotocol/sdk/types.js';
import { config } from '../config.js';

/**
 * Client for the Python tool helpers (started by src/toolsProcess.ts):
 *   meta   → meta_tools/   on 127.0.0.1:8811, user token in X-META-TOKEN (Meta access token)
 *   google → google_tools/ on 127.0.0.1:8812, user token in X-GOOGLE-ADS-TOKEN (Google OAuth refresh token)
 *
 * Both run FastMCP in stateless Streamable HTTP mode: every request is one JSON-RPC POST, no session.
 * (File name kept for history; it now serves both platforms.)
 */

export type HelperPlatform = 'meta' | 'google';

interface Helper {
  url: string;
  timeoutMs: number;
  tokenHeader: string;
}

const helpers: Record<HelperPlatform, Helper> = {
  meta: { url: config.metaTools.url, timeoutMs: config.metaTools.timeoutMs, tokenHeader: 'x-meta-token' },
  google: { url: config.googleTools.url, timeoutMs: config.googleTools.timeoutMs, tokenHeader: 'x-google-ads-token' },
};

export class UpstreamUnavailable extends Error {}

let rpcId = 0;

async function rpc<T>(platform: HelperPlatform, method: string, params: unknown, headers: Record<string, string> = {}, timeoutMs?: number): Promise<T> {
  const h = helpers[platform];
  const limit = timeoutMs ?? h.timeoutMs;
  const id = ++rpcId;
  const label = platform === 'meta' ? 'Meta' : 'Google Ads';
  let res: Response;
  try {
    res = await fetch(h.url, {
      method: 'POST',
      headers: { 'content-type': 'application/json', accept: 'application/json, text/event-stream', ...headers },
      body: JSON.stringify({ jsonrpc: '2.0', id, method, params }),
      signal: AbortSignal.timeout(limit),
    });
  } catch (err) {
    const timedOut = (err as Error).name === 'TimeoutError';
    throw new UpstreamUnavailable(timedOut ? `${label} tools service timed out after ${Math.round(limit / 1000)}s` : `${label} tools service is unreachable`);
  }
  const body = await res.text();
  if (!res.ok) throw new UpstreamUnavailable(`${label} tools service returned HTTP ${res.status}`);

  // Either a plain JSON-RPC response or an SSE stream of `data:` events; pick the reply to our id.
  const messages = (res.headers.get('content-type') ?? '').includes('text/event-stream')
    ? body
        .split(/\r?\n/)
        .filter((l) => l.startsWith('data:'))
        .map((l) => safeJson(l.slice(5).trim()))
    : [safeJson(body)];
  const reply = messages.find((m) => m && m.id === id);
  if (!reply) throw new UpstreamUnavailable(`${label} tools service sent no response`);
  if (reply.error) throw new Error(reply.error.message ?? `${label} tools service error`);
  return reply.result as T;
}

function safeJson(s: string): any {
  try {
    return JSON.parse(s);
  } catch {
    return null;
  }
}

// ---------- tools/list (cached per helper) ----------

const LIST_TTL_MS = 5 * 60_000;
const RETRY_AFTER_FAILURE_MS = 15_000;
type ToolCache = { tools: Tool[]; names: Set<string>; at: number };
const state: Record<HelperPlatform, { cache: ToolCache | null; lastFailureAt: number; inflight: Promise<ToolCache | null> | null }> = {
  meta: { cache: null, lastFailureAt: 0, inflight: null },
  google: { cache: null, lastFailureAt: 0, inflight: null },
};

/** The helper's tools, prepared for external clients. Returns null if the helper can't be reached. */
export async function upstreamTools(platform: HelperPlatform = 'meta'): Promise<{ tools: Tool[]; names: Set<string> } | null> {
  const s = state[platform];
  if (s.cache && Date.now() - s.cache.at < LIST_TTL_MS) return s.cache;
  if (!s.cache && Date.now() - s.lastFailureAt < RETRY_AFTER_FAILURE_MS) return null;
  s.inflight ??= (async () => {
    try {
      const { tools } = await rpc<{ tools: Tool[] }>(platform, 'tools/list', {}, {}, 10_000);
      const prepared = tools.map(prepareTool);
      s.cache = { tools: prepared, names: new Set(prepared.map((t) => t.name)), at: Date.now() };
    } catch (err) {
      s.lastFailureAt = Date.now();
      console.warn(`[${platform}-tools] tools/list failed: ${(err as Error).message}${s.cache ? ' (serving cached list)' : ''}`);
    }
    return s.cache; // a stale list beats no list if the service blips
  })().finally(() => (s.inflight = null));
  return s.inflight;
}

const WRITE_RE = /_(create|update|upload|reserve|delete|pause|enable|archive|remove|add|set|apply|dismiss|attach|link)(_|$)/;
const DESTRUCTIVE_RE = /_(update|delete|pause|archive|remove|dismiss)(_|$)/;

/** True if a tool name looks like it changes something in the ad account. */
export const isWriteTool = (name: string) => WRITE_RE.test(name);

/** Python docstrings come indented; also add the read/write hints clients use to decide when to ask the user. */
function prepareTool(t: Tool): Tool {
  const writes = isWriteTool(t.name);
  return {
    ...t,
    description: dedent(t.description ?? ''),
    annotations: {
      readOnlyHint: !writes,
      destructiveHint: writes && DESTRUCTIVE_RE.test(t.name),
      openWorldHint: true,
      ...t.annotations,
    },
  };
}

function dedent(s: string): string {
  const lines = s.replace(/\t/g, '    ').split('\n');
  // Ignore the first line: a docstring that starts on the same line as """ has no indent there.
  const indents = lines.slice(1).filter((l) => l.trim()).map((l) => l.length - l.trimStart().length);
  const min = indents.length ? Math.min(...indents) : 0;
  return lines.map((l, i) => (i === 0 ? l.trim() : l.slice(Math.min(min, l.length - l.trimStart().length)))).join('\n').trim();
}

// ---------- tools/call ----------

export interface UpstreamOutcome {
  result: CallToolResult;
  /** Set when the tool reported a failure (`{success:false}` envelope or MCP isError). */
  error: string | null;
  /** The platform said the credentials are dead: the connection must be reconnected. */
  reconnect: boolean;
  /** Graph / Google Ads API calls the tool made (`_upstream_calls`), removed from what the AI sees. */
  upstreamCalls: unknown[] | null;
}

const RECONNECT_TEXT = /invalid_grant|token has been expired or revoked|reconnect_token|OAuthException.*(190|102|463|467)/i;

export async function callUpstreamTool(
  platform: HelperPlatform,
  name: string,
  args: Record<string, unknown>,
  token: string,
): Promise<UpstreamOutcome> {
  const result = await rpc<CallToolResult>(platform, 'tools/call', { name, arguments: args }, { [helpers[platform].tokenHeader]: token });

  let error: string | null = null;
  let reconnect = false;
  let upstreamCalls: unknown[] | null = null;
  const content = (result.content ?? []).map((c) => {
    if (c.type !== 'text') return c;
    const parsed = safeJson(c.text);
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return c;
    // `_upstream_calls` is the helper's API-call trace: we keep it in the call log, the AI doesn't need it.
    const { _upstream_calls, ...clean } = parsed as Record<string, any>;
    if (Array.isArray(_upstream_calls)) upstreamCalls = [...(upstreamCalls ?? []), ..._upstream_calls];
    // Meta reports failures as {success:false, error:{…}}; Google as a flat {error:"…"} (isError stays false).
    if (clean.success === false || (clean.error && clean.success !== true)) {
      const e = clean.error;
      error = typeof e === 'string' ? (clean.message ? `${e}: ${clean.message}` : e) : (e?.message ?? clean.message ?? 'Tool failed');
      reconnect =
        clean.recovery === 'reconnect_token' || (typeof e === 'object' && e?.recovery === 'reconnect_token') || RECONNECT_TEXT.test(String(error));
    }
    return _upstream_calls === undefined ? c : { ...c, text: JSON.stringify(clean) };
  });
  if (result.isError && !error) {
    error = (result.content?.find((c) => c.type === 'text') as { text?: string } | undefined)?.text ?? 'Tool failed';
    reconnect = RECONNECT_TEXT.test(error);
  }

  const structured = result.structuredContent as Record<string, unknown> | undefined;
  if (structured && '_upstream_calls' in structured) {
    if (!upstreamCalls && Array.isArray(structured._upstream_calls)) upstreamCalls = structured._upstream_calls;
    delete structured._upstream_calls;
  }

  return { result: { ...result, content }, error, reconnect, upstreamCalls };
}

/** Quick check used at startup: is the helper already answering? */
export async function upstreamReachable(platform: HelperPlatform = 'meta'): Promise<boolean> {
  try {
    await rpc(platform, 'tools/list', {}, {}, 2_000);
    return true;
  } catch {
    return false;
  }
}
