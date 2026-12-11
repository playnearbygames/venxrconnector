import express, { type Request, type Response } from 'express';
import { StreamableHTTPServerTransport } from '@modelcontextprotocol/sdk/server/streamableHttp.js';
import { resolveMcpSecret } from '../repo.js';
import { provider, resourceMetadataUrl } from '../oauthServer.js';
import { type McpContext, buildMcpServer } from './server.js';
import { type Product, isProduct } from './common.js';

/**
 * Remote MCP endpoint (Streamable HTTP, stateless). Three ways in:
 *   POST /mcp  + "Authorization: Bearer vxa_…"   <- OAuth access token (Claude / ChatGPT "Connect" button)
 *   POST /mcp/<vxr_secret>                        <- private link pasted into any MCP client
 *   POST /mcp  + "Authorization: Bearer vxr_…"   <- same secret as an API token (n8n, scripts, Cursor)
 * Each works for the all-in-one connector (/mcp) and for the single-platform connectors
 * /mcp/meta, /mcp/google-ads and /mcp/dv360 (private link: /mcp/dv360/<vxr_secret>).
 * With no valid credentials the response is 401 + WWW-Authenticate pointing at our OAuth metadata,
 * which is how OAuth-capable clients discover the login flow.
 */
export function mcpRouter() {
  const router = express.Router();

  router.use(['/mcp', '/mcp/:token', '/mcp/:product/:token'], (req, res, next) => {
    // Auth is a bearer token or the secret in the URL, never cookies, so open CORS is safe for browser-based clients.
    res.setHeader('Access-Control-Allow-Origin', '*');
    res.setHeader('Access-Control-Allow-Methods', 'POST, GET, DELETE, OPTIONS');
    res.setHeader('Access-Control-Allow-Headers', 'Content-Type, Authorization, Mcp-Session-Id, Mcp-Protocol-Version, Last-Event-ID');
    res.setHeader('Access-Control-Expose-Headers', 'Mcp-Session-Id, WWW-Authenticate');
    if (req.method === 'OPTIONS') return void res.sendStatus(204);
    next();
  });

  const jsonRpcError = (res: Response, status: number, message: string) =>
    res.status(status).json({ jsonrpc: '2.0', error: { code: -32000, message }, id: null });

  const unauthorized = (res: Response, product: Product, message: string, invalid = false) => {
    res.setHeader(
      'WWW-Authenticate',
      `Bearer ${invalid ? 'error="invalid_token", ' : ''}error_description="${message.replace(/"/g, "'")}", resource_metadata="${resourceMetadataUrl(product)}"`,
    );
    jsonRpcError(res, 401, message);
  };

  async function authenticate(req: Request, pathSecret: string | undefined): Promise<Omit<McpContext, 'userAgent' | 'product'> | 'invalid' | null> {
    const bearer = req.get('authorization')?.match(/^Bearer\s+(.+)$/i)?.[1]?.trim();
    const secret = pathSecret ?? (bearer?.startsWith('vxr_') && !bearer.startsWith('vxr_rt_') ? bearer : undefined);
    if (secret) {
      const auth = await resolveMcpSecret(secret);
      return auth ? { userId: auth.userId, authKind: 'link', tokenId: auth.tokenId, oauthTokenId: null, oauthClient: null } : 'invalid';
    }
    if (!bearer) return null;
    try {
      const info = await provider.verifyAccessToken(bearer);
      const extra = info.extra as { userId: string; oauthTokenId: string; clientName: string | null };
      return { userId: extra.userId, authKind: 'oauth', tokenId: null, oauthTokenId: extra.oauthTokenId, oauthClient: extra.clientName };
    } catch {
      return 'invalid';
    }
  }

  async function handle(req: Request, res: Response, product: Product, pathSecret: string | undefined) {
    const auth = await authenticate(req, pathSecret);
    if (auth === null) return unauthorized(res, product, 'Sign in required. Connect this server from your AI client, or use your private link.');
    if (auth === 'invalid')
      return pathSecret
        ? jsonRpcError(res, 401, 'Invalid or revoked MCP link. Get a fresh one from your dashboard.')
        : unauthorized(res, product, 'The access token is invalid or expired.', true);

    const server = buildMcpServer({ ...auth, product, userAgent: req.get('user-agent') ?? null });
    const transport = new StreamableHTTPServerTransport({ sessionIdGenerator: undefined, enableJsonResponse: true });
    res.on('close', () => {
      transport.close().catch(() => {});
      server.close().catch(() => {});
    });
    try {
      await server.connect(transport);
      await transport.handleRequest(req, res, req.body);
    } catch (err) {
      console.error('[mcp] request failed', err);
      if (!res.headersSent) jsonRpcError(res, 500, 'Internal server error');
    }
  }

  // Large enough for image/video uploads sent as base64 in the arguments.
  const json = express.json({ limit: '50mb' });
  // /mcp/<connector>/<secret>: a single-platform connector via private link.
  router.post('/mcp/:product/:token', json, (req, res) => {
    const product = String(req.params.product);
    if (!isProduct(product)) return void jsonRpcError(res, 404, 'Unknown connector');
    return handle(req, res, product, String(req.params.token));
  });
  // /mcp/<connector> (OAuth / bearer) or /mcp/<secret> (all-in-one private link).
  router.post('/mcp/:token', json, (req, res) => {
    const seg = String(req.params.token);
    return isProduct(seg) ? handle(req, res, seg, undefined) : handle(req, res, 'all', seg);
  });
  router.post('/mcp', json, (req, res) => handle(req, res, 'all', undefined));

  // Stateless server: no standalone SSE stream and no sessions to delete.
  const notAllowed = (_req: Request, res: Response) => {
    res.setHeader('Allow', 'POST');
    jsonRpcError(res, 405, 'Method not allowed');
  };
  router.get(['/mcp', '/mcp/:token', '/mcp/:product/:token'], notAllowed);
  router.delete(['/mcp', '/mcp/:token', '/mcp/:product/:token'], notAllowed);

  return router;
}
