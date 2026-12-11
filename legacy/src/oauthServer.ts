import express, { type Response as ExpressResponse } from 'express';
import { mcpAuthRouter } from '@modelcontextprotocol/sdk/server/auth/router.js';
import type { AuthorizationParams, OAuthServerProvider } from '@modelcontextprotocol/sdk/server/auth/provider.js';
import type { OAuthRegisteredClientsStore } from '@modelcontextprotocol/sdk/server/auth/clients.js';
import type { AuthInfo } from '@modelcontextprotocol/sdk/server/auth/types.js';
import { InvalidGrantError, InvalidTokenError } from '@modelcontextprotocol/sdk/server/auth/errors.js';
import type { OAuthClientInformationFull, OAuthTokens } from '@modelcontextprotocol/sdk/shared/auth.js';
import { config } from './config.js';
import { decrypt, encrypt, randomToken, sha256 } from './crypto.js';
import { one, query } from './db.js';
import type { User } from './repo.js';

/**
 * MCP OAuth 2.1 authorization server (dynamic client registration + PKCE), so Claude, ChatGPT and other
 * clients can connect with a "Connect" button instead of a pasted secret link.
 *
 *   Client → POST /mcp (no token) → 401 + WWW-Authenticate: resource_metadata=…
 *          → /.well-known/oauth-protected-resource/mcp → /.well-known/oauth-authorization-server
 *          → POST /register → GET /authorize → /oauth/consent (log in + approve) → redirect with ?code
 *          → POST /token (code + PKCE verifier) → access + refresh token → POST /mcp with Bearer token
 */

const ACCESS_TTL_SEC = 3600;
const REFRESH_TTL_SEC = 90 * 24 * 3600;
const CODE_TTL_SEC = 300;
const REQUEST_TTL_SEC = 30 * 60;
export const MCP_SCOPE = 'ads';

export const mcpResourceUrl = () => new URL(`${config.baseUrl}/mcp`);
/** Protected-resource metadata URL (RFC 9728) for the all-in-one connector or one of /mcp/meta, /mcp/google-ads, /mcp/dv360. */
export const resourceMetadataUrl = (product = 'all') =>
  `${config.baseUrl}/.well-known/oauth-protected-resource/mcp${product === 'all' ? '' : `/${product}`}`;

const PRODUCT_NAMES: Record<string, string> = { meta: 'Meta Ads', 'google-ads': 'Google Ads', dv360: 'Display & Video 360' };

// ---------------- Clients ----------------
const clientsStore: OAuthRegisteredClientsStore = {
  async getClient(clientId) {
    const row = await one<{ info: any }>('select info from oauth_clients where client_id = $1', [clientId]);
    if (!row) return undefined;
    const info = { ...row.info };
    if (info.client_secret_enc) info.client_secret = decrypt(info.client_secret_enc);
    delete info.client_secret_enc;
    return info as OAuthClientInformationFull;
  },
  async registerClient(client) {
    const full = client as OAuthClientInformationFull;
    const stored: Record<string, unknown> = { ...full };
    delete stored.client_secret;
    if (full.client_secret) stored.client_secret_enc = encrypt(full.client_secret);
    await query('insert into oauth_clients(client_id, client_secret_hash, info) values ($1, $2, $3)', [
      full.client_id,
      full.client_secret ? sha256(full.client_secret) : null,
      JSON.stringify(stored),
    ]);
    return full;
  },
};

// ---------------- Tokens ----------------
async function issueTokens(clientId: string, userId: string, scopes: string, resource: string | null): Promise<OAuthTokens> {
  const access = `vxa_${randomToken(32)}`;
  const refresh = `vxr_rt_${randomToken(32)}`;
  await query(
    `insert into oauth_tokens(client_id, user_id, access_hash, refresh_hash, scopes, resource, access_expires_at, refresh_expires_at)
     values ($1, $2, $3, $4, $5, $6, now() + make_interval(secs => $7), now() + make_interval(secs => $8))`,
    [clientId, userId, sha256(access), sha256(refresh), scopes, resource, ACCESS_TTL_SEC, REFRESH_TTL_SEC],
  );
  return { access_token: access, token_type: 'bearer', expires_in: ACCESS_TTL_SEC, refresh_token: refresh, scope: scopes };
}

export const provider: OAuthServerProvider = {
  get clientsStore() {
    return clientsStore;
  },

  /** Park the request and send the user to our login + consent page. */
  async authorize(client: OAuthClientInformationFull, params: AuthorizationParams, res: ExpressResponse) {
    const id = randomToken(24);
    await query(
      `insert into oauth_requests(id, client_id, params, expires_at) values ($1, $2, $3, now() + make_interval(secs => $4))`,
      [
        id,
        client.client_id,
        JSON.stringify({
          redirectUri: params.redirectUri,
          state: params.state ?? null,
          scopes: params.scopes?.length ? params.scopes : [MCP_SCOPE],
          codeChallenge: params.codeChallenge,
          resource: params.resource?.href ?? null,
        }),
        REQUEST_TTL_SEC,
      ],
    );
    res.redirect(`/oauth/consent?req=${encodeURIComponent(id)}`);
  },

  async challengeForAuthorizationCode(client, code) {
    const row = await one<{ code_challenge: string }>(
      'select code_challenge from oauth_codes where code_hash = $1 and client_id = $2',
      [sha256(code), client.client_id],
    );
    if (!row) throw new InvalidGrantError('Invalid authorization code');
    return row.code_challenge;
  },

  async exchangeAuthorizationCode(client, code, _verifier, redirectUri, resource) {
    // Single use: mark it used in the same statement that reads it.
    const row = await one<{ user_id: string; redirect_uri: string; scopes: string | null; resource: string | null }>(
      `update oauth_codes set used_at = now()
        where code_hash = $1 and client_id = $2 and used_at is null and expires_at > now()
        returning user_id, redirect_uri, scopes, resource`,
      [sha256(code), client.client_id],
    );
    if (!row) throw new InvalidGrantError('Authorization code is invalid, expired or already used');
    if (redirectUri && redirectUri !== row.redirect_uri) throw new InvalidGrantError('redirect_uri does not match');
    if (resource && row.resource && resource.href !== row.resource) throw new InvalidGrantError('resource does not match');
    return issueTokens(client.client_id, row.user_id, row.scopes ?? MCP_SCOPE, row.resource);
  },

  async exchangeRefreshToken(client, refreshToken) {
    // Rotate: the old pair stops working as soon as a new one is issued.
    const row = await one<{ user_id: string; scopes: string | null; resource: string | null }>(
      `update oauth_tokens set revoked_at = now()
        where refresh_hash = $1 and client_id = $2 and revoked_at is null and refresh_expires_at > now()
        returning user_id, scopes, resource`,
      [sha256(refreshToken), client.client_id],
    );
    if (!row) throw new InvalidGrantError('Refresh token is invalid or expired');
    return issueTokens(client.client_id, row.user_id, row.scopes ?? MCP_SCOPE, row.resource);
  },

  async verifyAccessToken(token): Promise<AuthInfo> {
    const row = await one<{ id: string; client_id: string; user_id: string; scopes: string | null; resource: string | null; exp: number; client_name: string | null }>(
      `select t.id, t.client_id, t.user_id, t.scopes, t.resource, extract(epoch from t.access_expires_at)::bigint as exp,
              c.info->>'client_name' as client_name
         from oauth_tokens t join oauth_clients c on c.client_id = t.client_id
         join users u on u.id = t.user_id
        where t.access_hash = $1 and t.revoked_at is null and t.access_expires_at > now() and u.suspended_at is null`,
      [sha256(token)],
    );
    if (!row) throw new InvalidTokenError('Invalid or expired access token');
    query('update oauth_tokens set last_used_at = now() where id = $1', [row.id]).catch(() => {});
    return {
      token,
      clientId: row.client_id,
      scopes: (row.scopes ?? MCP_SCOPE).split(' '),
      expiresAt: Number(row.exp),
      resource: row.resource ? new URL(row.resource) : undefined,
      extra: { userId: row.user_id, oauthTokenId: row.id, clientName: row.client_name },
    };
  },

  async revokeToken(client, request) {
    const h = sha256(request.token);
    await query(
      'update oauth_tokens set revoked_at = now() where client_id = $1 and (access_hash = $2 or refresh_hash = $2) and revoked_at is null',
      [client.client_id, h],
    );
  },
};

// ---------------- Routes ----------------

/** Standard endpoints (/register, /authorize, /token, /revoke, /.well-known/*). Mount at the app root. */
export function oauthServerRouter() {
  const r = express.Router();
  r.use(
    mcpAuthRouter({
      provider,
      issuerUrl: new URL(config.baseUrl),
      resourceServerUrl: mcpResourceUrl(),
      scopesSupported: [MCP_SCOPE],
      resourceName: `${config.company.name} Ads MCP`,
      serviceDocumentationUrl: new URL(`${config.baseUrl}/docs`),
    }),
  );
  // Single-platform connectors: the resource is the connector's own URL, as RFC 9728 requires.
  r.get('/.well-known/oauth-protected-resource/mcp/:product', (req, res) => {
    const product = String(req.params.product);
    if (!PRODUCT_NAMES[product]) return void res.sendStatus(404);
    res.setHeader('Access-Control-Allow-Origin', '*');
    res.json({
      resource: `${config.baseUrl}/mcp/${product}`,
      authorization_servers: [new URL(config.baseUrl).href],
      scopes_supported: [MCP_SCOPE],
      bearer_methods_supported: ['header'],
      resource_name: `${config.company.name} ${PRODUCT_NAMES[product]} MCP`,
      resource_documentation: `${config.baseUrl}/docs`,
    });
  });
  // Some clients look for the resource metadata at the root path too.
  r.get('/.well-known/oauth-protected-resource', (_req, res) =>
    res.json({
      resource: mcpResourceUrl().href,
      authorization_servers: [new URL(config.baseUrl).href],
      scopes_supported: [MCP_SCOPE],
      resource_name: `${config.company.name} Ads MCP`,
    }),
  );
  return r;
}

export interface PendingAuthorization {
  id: string;
  clientId: string;
  clientName: string;
  redirectUri: string;
  state: string | null;
  scopes: string[];
  codeChallenge: string;
  resource: string | null;
}

export async function loadPendingAuthorization(id: string): Promise<PendingAuthorization | null> {
  const row = await one<{ id: string; client_id: string; params: any; info: any }>(
    `select r.id, r.client_id, r.params, c.info from oauth_requests r join oauth_clients c on c.client_id = r.client_id
      where r.id = $1 and r.expires_at > now()`,
    [id],
  );
  if (!row) return null;
  return {
    id: row.id,
    clientId: row.client_id,
    clientName: row.info?.client_name || 'An AI assistant',
    redirectUri: row.params.redirectUri,
    state: row.params.state,
    scopes: row.params.scopes,
    codeChallenge: row.params.codeChallenge,
    resource: row.params.resource,
  };
}

/** The user approved or denied: finish the OAuth redirect back to the client. */
export async function completeAuthorization(req: PendingAuthorization, user: User | null, approved: boolean): Promise<string> {
  await query('delete from oauth_requests where id = $1', [req.id]);
  const back = new URL(req.redirectUri);
  if (req.state) back.searchParams.set('state', req.state);
  if (!approved || !user) {
    back.searchParams.set('error', 'access_denied');
    back.searchParams.set('error_description', 'The user denied access');
    return back.href;
  }
  const code = randomToken(32);
  await query(
    `insert into oauth_codes(code_hash, client_id, user_id, redirect_uri, code_challenge, scopes, resource, expires_at)
     values ($1, $2, $3, $4, $5, $6, $7, now() + make_interval(secs => $8))`,
    [sha256(code), req.clientId, user.id, req.redirectUri, req.codeChallenge, req.scopes.join(' '), req.resource, CODE_TTL_SEC],
  );
  back.searchParams.set('code', code);
  return back.href;
}

/** Apps the user has connected over OAuth (for the dashboard "Connected apps" list). */
export const listOAuthApps = (userId: string) =>
  query<{ client_id: string; client_name: string | null; created_at: Date; last_used_at: Date | null }>(
    `select t.client_id, c.info->>'client_name' as client_name, min(t.created_at) as created_at, max(t.last_used_at) as last_used_at
       from oauth_tokens t join oauth_clients c on c.client_id = t.client_id
      where t.user_id = $1 and t.revoked_at is null and t.refresh_expires_at > now()
      group by t.client_id, c.info->>'client_name' order by max(t.created_at) desc`,
    [userId],
  );

export const revokeOAuthApp = (userId: string, clientId: string) =>
  query('update oauth_tokens set revoked_at = now() where user_id = $1 and client_id = $2 and revoked_at is null', [userId, clientId]);

