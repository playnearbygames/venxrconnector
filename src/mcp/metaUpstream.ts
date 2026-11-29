import type { CallToolResult, Tool } from '@modelcontextprotocol/sdk/types.js';
import { config } from '../config.js';

/**
 * Client for the Meta tools helper process (meta_tools/, started by src/metaMcpProcess.ts).
 *
 * It runs FastMCP in stateless Streamable HTTP mode, so every request stands alone: no initialize
 * handshake or session, just one JSON-RPC POST. It reads the user's Meta token from X-META-TOKEN.
 */

export class UpstreamUnavailable extends Error {}

let rpcId = 0;

async function rpc<T>(method: string, params: unknown, headers: Record<string, string> = {}, timeoutMs = config.metaTools.timeoutMs): Promise<T> {
  const id = ++rpcId;
  let res: Response;
  try {
    res = await fetch(config.metaTools.url, {
      method: 'POST',
      headers: { 'content-type': 'application/json', accept: 'application/json, text/event-stream', ...headers },
      body: JSON.stringify({ jsonrpc: '2.0', id, method, params }),
      signal: AbortSignal.timeout(timeoutMs),
    });
  } catch (err) {
    const timedOut = (err as Error).name === 'TimeoutError';
    throw new UpstreamUnavailable(timedOut ? `Meta tools service timed out after ${Math.round(timeoutMs / 1000)}s` : 'Meta tools service is unreachable');
  }
  const body = await res.text();
  if (!res.ok) throw new UpstreamUnavailable(`Meta tools service returned HTTP ${res.status}`);

  // Either a plain JSON-RPC response or an SSE stream of `data:` events; pick the reply to our id.
  const messages = (res.headers.get('content-type') ?? '').includes('text/event-stream')
    ? body
        .split(/\r?\n/)
        .filter((l) => l.startsWith('data:'))
        .map((l) => safeJson(l.slice(5).trim()))
    : [safeJson(body)];
  const reply = messages.find((m) => m && m.id === id);
  if (!reply) throw new UpstreamUnavailable('Meta tools service sent no response');
  if (reply.error) throw new Error(reply.error.message ?? 'Meta tools service error');
  return reply.result as T;
}

function safeJson(s: string): any {
  try {
    return JSON.parse(s);
  } catch {
    return null;
  }
}

// ---------- tools/list (cached) ----------

const LIST_TTL_MS = 5 * 60_000;
const RETRY_AFTER_FAILURE_MS = 15_000;
type ToolCache = { tools: Tool[]; names: Set<string>; at: number };
let cache: ToolCache | null = null;
let lastFailureAt = 0;
let inflight: Promise<ToolCache | null> | null = null;

/** The service's tools, prepared for external clients. Returns null if the service can't be reached. */
export async function upstreamTools(): Promise<{ tools: Tool[]; names: Set<string> } | null> {
  if (cache && Date.now() - cache.at < LIST_TTL_MS) return cache;
  if (!cache && Date.now() - lastFailureAt < RETRY_AFTER_FAILURE_MS) return null;
  inflight ??= (async () => {
    try {
      const { tools } = await rpc<{ tools: Tool[] }>('tools/list', {}, {}, 10_000);
      const prepared = tools.map(prepareTool);
      cache = { tools: prepared, names: new Set(prepared.map((t) => t.name)), at: Date.now() };
    } catch (err) {
      lastFailureAt = Date.now();
      console.warn(`[meta-mcp] tools/list failed: ${(err as Error).message}${cache ? ' (serving cached list)' : ''}`);
    }
    return cache; // a stale list beats no list if the service blips
  })().finally(() => (inflight = null));
  return inflight;
}

const WRITE_RE = /_(create|update|upload|reserve|delete|pause|archive)(_|$)/;
const DESTRUCTIVE_RE = /_(update|delete|pause|archive)(_|$)/;

/** Python docstrings come indented; also add the read/write hints clients use to decide when to ask the user. */
function prepareTool(t: Tool): Tool {
  const writes = WRITE_RE.test(t.name);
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
  /** Meta said the token is dead (codes 102/190/463/467): the connection must be reconnected. */
  reconnect: boolean;
}

export async function callUpstreamTool(name: string, args: Record<string, unknown>, auth: { metaToken: string }): Promise<UpstreamOutcome> {
  const result = await rpc<CallToolResult>(
    'tools/call',
    { name, arguments: args },
    { 'x-meta-token': auth.metaToken },
  );

  let error: string | null = null;
  let reconnect = false;
  const content = (result.content ?? []).map((c) => {
    if (c.type !== 'text') return c;
    const parsed = safeJson(c.text);
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return c;
    // `_upstream_calls` is the service's internal Graph-call trace for the company dashboard: noise for an AI client.
    const { _upstream_calls, ...clean } = parsed as Record<string, any>;
    if (clean.success === false) {
      const e = clean.error;
      error = typeof e === 'string' ? (clean.message ? `${e}: ${clean.message}` : e) : (e?.message ?? clean.message ?? 'Tool failed');
      reconnect = typeof e === 'object' && e?.recovery === 'reconnect_token';
    }
    return _upstream_calls === undefined ? c : { ...c, text: JSON.stringify(clean) };
  });
  if (result.isError && !error) error = (result.content?.find((c) => c.type === 'text') as { text?: string } | undefined)?.text ?? 'Tool failed';

  const structured = result.structuredContent as Record<string, unknown> | undefined;
  if (structured && '_upstream_calls' in structured) delete structured._upstream_calls;

  return { result: { ...result, content }, error, reconnect };
}

/** Quick check used at startup: is the helper already answering? */
export async function upstreamReachable(): Promise<boolean> {
  try {
    await rpc('tools/list', {}, {}, 2_000);
    return true;
  } catch {
    return false;
  }
}
