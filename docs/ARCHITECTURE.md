# venxr architecture

venxr is a hosted MCP server for Meta Ads and Google Ads. Users sign up on the website, connect their ad
accounts, and add one server URL to Claude, ChatGPT, Cursor or any MCP client. Every tool call is traced.

```
frontend/  React + Vite + TypeScript. Public pages are pre-rendered at build time; the app is a SPA.
backend/   FastAPI (Python 3.11+). JSON API, MCP endpoint, OAuth server, webhooks, and it serves the built frontend.
  tools/   The Meta (89) and Google Ads (91) tool services (FastMCP), plus tools/connectors: 20 more platforms
           (187 tools) in one process, ported from Vajra v3. The backend starts them as private
           processes on 127.0.0.1 and proxies tool calls to them.
  migrations/  Plain SQL migrations, applied in order at startup (tracked in schema_migrations).
docs/      This file.
legacy/    The previous Node/Express implementation, kept as a reference until the rewrite is verified.
```

## Runtime

```
Browser ──► FastAPI ──► /api/v1/*         JSON API (cookie session)
                    ──► /auth/*, /connect/*, /oauth/{meta,google}/callback   browser redirects (OAuth)
                    ──► /mcp, /mcp/{secret}   MCP (Streamable HTTP, stateless, JSON responses)
                    ──► /.well-known/*, /register, /authorize, /token, /revoke   MCP OAuth 2.1 server
                    ──► /webhooks/dodo, /meta/data-deletion
                    ──► everything else: built frontend (pre-rendered HTML for public pages, SPA shell otherwise)
MCP client ──► /mcp ──► plan checks ──► tools (meta :8811 / google :8812) ──► Meta Graph API / Google Ads API
                                     ──► connectors :8813 /<platform>/mcp ──► DV360, LinkedIn, Amazon, … APIs
                                     └─► tool_calls (trace)
```

In development the Vite dev server (port 5173) serves the frontend and proxies the backend paths above to
FastAPI on port 8000.

## Backend layout

```
backend/
  pyproject.toml           dependencies, ruff, pytest config
  app/
    main.py                create_app(): middleware, routers, lifespan (migrations, tool services), static frontend
    core/
      config.py            Settings (pydantic-settings, reads ../.env)
      database.py          async SQLAlchemy engine + session dependency
      security.py          password hashing (scrypt), AES-256-GCM token encryption, random tokens, sha256
      errors.py            AppError + JSON error handler
      logging.py
    db/
      models.py            SQLAlchemy ORM models for every table
      migrate.py           SQL migration runner (compatible with the existing schema_migrations table)
    api/
      deps.py              current_user / require_user / require_admin, CSRF header check
      routes/              one module per area: public, auth, social, account, dashboard, connections,
                           activity, billing, admin, oauth_consent, webhooks
    schemas/               Pydantic request/response models per area
    services/              business logic per area (auth, social, email, plans, usage, billing_dodo,
                           admin, admin_actions, connections, meta, google)
    mcp/                   gateway.py (MCP server + plan checks + tracing), tools_client.py (tool services),
                           tools_process.py (start/restart), oauth_provider.py (OAuth 2.1 server), routes.py
  tests/                   pytest (runs against a local Postgres)
```

Conventions: routes are thin (validate, call a service, return a schema); services hold the logic and talk to
the database through the async session; raw SQL only for analytics queries (admin, usage), always with bound
parameters. All timestamps are UTC.

## Public pages and pre-rendering (frontend)

`npm run build` builds the app, renders the public pages once with `src/entry-server.tsx`, and
`scripts/prerender.mjs` writes them to `dist/<page>/index.html` (the backend serves those files). The home page's
platform list comes from `frontend/src/lib/platforms.json`, written from the platform registry by
`python -m app.services.platforms.export`; `tests/test_connectors.py` fails when it is out of date. After the page
loads, `/api/v1/meta` replaces it with tool counts and which platforms this server can connect (the rest show as
coming soon).

## Metering: logging and counting every tool call (app/metering)

Billing is a monthly quota of tool calls, so the call log *is* the meter. One path, for every platform and tool:

    gateway.call_tool → _route (which platform, how to run) → metering.metered() → quota slot → run → one tool_calls row

- `meter.py` `metered()` is the only way a tool runs; `refused()` logs calls that can't be routed (unknown tool,
  platform not connected). Each row: user, credential, client, platform, tool, account, arguments, response
  (truncated, scrubbed), platform API calls, duration, status and `billable`.
- **Billable** = the tool ran against the platform (success, or an error the platform returned). Not billable =
  refused before running: plan limit (`blocked`), not connected / needs reconnect, invalid arguments, tool service
  down, a failure on our side. `usage.BILLED_THIS_MONTH_SQL` is the one definition the quota, dashboard and admin
  pages count with (migration 007 adds the column).
- `quota.py` checks the month's calls and the enabled accounts, and reserves a slot while the tool runs, so parallel
  calls can't overshoot the limit.
- `recorder.py` writes rows in the background in batches; a failed write is retried, then kept in a spill file
  (`CALL_SPILL_FILE`, default `backend/var/unwritten_tool_calls.jsonl`; use a persistent volume in production) and
  written on the next start with its original time. Nothing queued is lost at shutdown.
- A new connector or tool needs nothing here. `tests/test_metering.py` reads every tool of every tool service from
  source and calls each through `/mcp`, checking it is logged once and billed once.

## More platforms (backend/tools/connectors)

Twenty platforms beyond Meta and Google Ads, ported from Vajra v3 `services/connectors` (same code; the shared `kit`
adapted to mcp 1.x FastMCP, product name changed):

| Kind | Platforms | Connects with |
|---|---|---|
| Ads | DV360, CM360, SA360 | Google sign-in (the Google Ads OAuth client, extra scopes) |
| Ads | Amazon Ads, Microsoft Ads, LinkedIn Ads, Snapchat Ads, Pinterest Ads, Flipkart Ads | their OAuth 2 sign-in |
| Ads | X Ads | OAuth 1.0a sign-in |
| Ads | The Trade Desk, ChatGPT Ads | a pasted API token / key |
| Analytics | GA4, Adobe Analytics | Google / Adobe sign-in |
| Attribution | AppsFlyer, Adjust | a pasted API token |
| Verification | DoubleVerify | a pasted API token |
| Commerce | Shopify | the store's own app (client ID + secret → 24-hour tokens, renewed) |
| SEO | Search Console, Ahrefs | Google sign-in / a pasted API key |

How it fits together:

- `tools/connectors/host.py` serves every connector in one process at `/<platform>/mcp` (127.0.0.1:CONNECTORS_PORT);
  `app/mcp/tools_process.py` starts and supervises it like the Meta and Google services.
- `app/services/platforms/` (one job per module):
  `registry.py` what each platform is (`SPECS`: name, kind, sign-in kind, scopes, the platform's words for
  account/campaign/ad set/ad, the tool listing accounts, extra headers); `signin.py` OAuth 2, X's OAuth 1.0a and
  Shopify token exchange and renewal; `tokens.py` a valid token per connection and the connector call headers;
  `connect.py` sign-in state and saving a connection; `views.py` what the dashboard shows. Adding a platform = a
  folder in `tools/connectors` + one `Spec`.
- Connect: `GET /connect/{platform}` → the platform's consent page → `GET /oauth/callback` (one redirect URI for all
  of them; platform, state and PKCE verifier travel in an encrypted cookie). Token platforms and Shopify:
  `POST /api/v1/platforms/{key}/token`. Both list the login's accounts before saving.
- Dashboard API (`app/api/routes/platforms.py`): `GET /api/v1/platforms` (all, grouped by kind),
  `GET /api/v1/platforms/{key}` (connection, accounts with the AI-access switch, tools, example questions),
  `PUT /api/v1/platforms/{key}/accounts`. UI: `frontend/src/features/platforms` (/dashboard/platforms and
  /dashboard/platforms/:key).
- MCP: `tools/list` adds the tools of each platform **the user has connected**, named `<platform>_<tool>` (e.g.
  `linkedin_ads_run_report`). A call carries `X-Internal-Key`, the user's (renewed) token, extras such as
  `X-Developer-Token`, and `X-Allowed-Accounts` = the accounts enabled under the plan: the connector refuses every
  other account, in arguments and in results. Meta and Google results get the same treatment in the gateway
  (`app/mcp/account_filter.py`, ported from main's Node change). Write tools (readOnlyHint false) get `X-Platform-Write: 1`; MCP clients
  ask the user before running them. A 401 renews the token once, then marks the connection "needs reconnect".
- Plans: the account limit counts accounts across every platform. Migration 006 widens `connections.platform`.
- Limits kept from v3 but not carried over: one connection per platform per user (v3 allows several, e.g. one
  ChatGPT Ads key per account) and the "your own app" option.

## Compatibility with existing data

The database schema is unchanged (migrations 001–005). These formats must stay byte-compatible:

| What | Format |
|---|---|
| Password hash | `scrypt$16384$8$1$<salt b64>$<key b64>` (N=16384, r=8, p=1, 64-byte key) |
| Encrypted tokens | `v1:<iv b64>:<tag b64>:<ciphertext b64>`, AES-256-GCM, 12-byte IV, key = base64 `ENCRYPTION_KEY` |
| Session cookie | `sid` = random token; DB stores `sha256(token)` hex in `sessions.id_hash` |
| MCP private link | `vxr_…` secret; DB stores sha256 hex + encrypted copy |
| OAuth tokens | `vxa_…` access, `vxr_rt_…` refresh; DB stores sha256 hex |

## API (JSON, prefix `/api/v1`)

Session: httpOnly cookie `sid` (SameSite=Lax, Secure in production). State-changing requests (`POST`, `PUT`,
`PATCH`, `DELETE`) must send `X-Requested-With: venxr`; requests without it get 403 (CSRF protection).
Errors: `{"error": {"code": "string", "message": "human readable"}}` with a 4xx/5xx status.

### Public
| Method | Path | Response |
|---|---|---|
| GET | `/meta` | `{brand, publicUrl, mcpUrl, supportEmail, paymentProcessor, googleEnabled, toolCounts:{meta,google,total}, plans:[Plan], billing:{provider:"dodo", ready, oneTime}, authProviders:[{id,label}]}` |
| GET | `/tools` | `{meta:[names], google:[names]}` |
| GET | `/data-deletion/{code}` | `{code, status}` or 404 |

`Plan = {id, name, tagline, monthly, yearly, calls, accounts, features[], highlight}`

### Auth
| Method | Path | Body → Response |
|---|---|---|
| GET | `/auth/me` | → `User` or 401 |
| POST | `/auth/signup` | `{email, password}` → `User` (sets cookie, sends confirmation email) |
| POST | `/auth/login` | `{email, password}` → `User` |
| POST | `/auth/logout` | → 204 |
| POST | `/auth/forgot` | `{email}` → 204 (same answer whether or not the account exists) |
| GET | `/auth/reset/{token}` | → `{email}` or 410 |
| POST | `/auth/reset` | `{token, password}` → `User` (signs out other sessions, logs in) |
| POST | `/auth/verify` | `{token}` → 204 or 410 |
| POST | `/auth/verify/resend` | → 204 |

`User = {id, email, name, avatarUrl, emailVerified, hasPassword, isAdmin, isSuperAdmin, createdAt}`

Browser redirects (not JSON): `GET /auth/{google|github|microsoft|facebook|linkedin}/start?next=&mode=login|link`
→ provider → `GET /auth/{provider}/callback` → redirect to `next` (or `/login?err=…`).

### Account
| Method | Path | Body → Response |
|---|---|---|
| GET | `/account` | → `{user, identities:[{provider,email,createdAt,lastLoginAt}], providers:[{id,label}], sessions}` |
| POST | `/account/password` | `{current?, password}` → 204 (other sessions signed out) |
| DELETE | `/account/identities/{provider}` | → 204 (409 if it's the last sign-in method) |
| POST | `/account/sessions/revoke-others` | → `{revoked}` |
| DELETE | `/account` | → 204 (409 while a paid subscription is active) |

### Dashboard
| Method | Path | Response |
|---|---|---|
| GET | `/dashboard` | `{serverUrl, privateLink, connections:{meta,google}, plan:{id,name,calls,accounts}, usage:{thisMonth, enabledAccounts, total, last30, errors30, daily[14], recent[8]}, oauthApps[], tools:{meta[],google[]}, googleEnabled, metaConfigured, googleConfigured}` |
| POST | `/mcp-link/regenerate` | → `{privateLink}` |
| POST | `/connections/{meta|google}/refresh` | → `{accounts}` |
| DELETE | `/connections/{meta|google}` | → 204 |
| DELETE | `/oauth-apps/{clientId}` | → 204 |
| GET | `/accounts` | → `{plan, rows:[{platform,id,name,currency,status,business,enabled}]}` |
| PUT | `/accounts` | `{enabled:[ids]}` → same as GET (422 if over the plan limit) |
| GET | `/activity?platform&status&tool&q&page` | → `{rows, total, page, pages, tools[], retentionDays, stats}` |
| GET | `/activity/{id}` | → call detail (arguments, response, upstream calls, …) |

`Connection = {platform, status, accountName, accounts:[...], tokenExpiresAt, lastError, syncedAt}` or `null`.
Browser redirects: `GET /connect/{meta|google}` → provider → `GET /oauth/{meta|google}/callback` → `/dashboard?msg=…`.

### Billing (Dodo Payments)
| Method | Path | Body → Response |
|---|---|---|
| GET | `/billing` | → `{plan, subscription, ended, used, ready, oneTime}` |
| POST | `/billing/checkout` | `{plan, interval}` → `{url}` (hosted checkout) |
| POST | `/billing/portal` | → `{url}` |
| POST | `/billing/change` | `{plan, interval}` → `{url?}` (subscription mode) |
| POST | `/billing/sync` | → `{subscription}` (after returning from checkout) |

### MCP OAuth consent
| Method | Path | Body → Response |
|---|---|---|
| GET | `/oauth/consent/{requestId}` | → `{clientName, redirectHost, email}` or 410 |
| POST | `/oauth/consent` | `{requestId, approve}` → `{redirect}` |

### Admin (404 unless admin)
`GET /admin/overview`, `/admin/users?q&plan&platform&state&sort`, `/admin/users/{id}`, `/admin/connections?platform&status`,
`/admin/usage?days`, `/admin/calls?…` (same filters as activity), `/admin/calls/{id}`, `/admin/billing`, `/admin/apps`,
`/admin/system`; `POST /admin/users/{id}/actions` `{action, …}` → `{message}`.
Actions: `comp_plan {plan, months, reason}`, `remove_comp`, `suspend {reason}`, `unsuspend`, `sign_out`,
`revoke_ai_access`, `revoke_app {clientId}`, `disconnect_platform {platform}`, `make_admin`, `remove_admin`,
`delete_user {confirm}`. Super admins (`ADMIN_EMAILS`) only: roles and deletion. Every action is audit-logged.

## Security

Protected by default: every router is built with `public_router()`, `user_router()` or `admin_router()`
(`app/api/deps.py`), so a new endpoint is rate-limited and either explicitly public, signed-in only or admin only.

| Layer | What it does |
|---|---|
| Rate limits (`core/ratelimit.py`) | Global ceiling per IP on every request, plus per-route policies: `auth` 20/15 min, `email` 6/hour, `oauth` 30/min, `mcp` 120/min per credential, `oauth_server` 60/min, `billing` 20/min, `admin_action` 30/min, `api` 240/min per user, `public` 120/min per IP. 429 + `Retry-After`. |
| Sessions | Random 32-byte cookie, only its SHA-256 stored; httpOnly, SameSite=Lax, Secure in production; rotated on login; all sessions revoked on password reset, suspension, deletion. |
| CSRF | `X-Requested-With: venxr` required on API writes (cross-site forms can't send custom headers) + SameSite cookies. |
| Headers | CSP (`script-src 'self'`, no inline scripts), HSTS (production), X-Frame-Options DENY, nosniff, Referrer-Policy, Permissions-Policy, COOP. |
| Input | Pydantic schemas with length limits; 1 MB body limit (50 MB for MCP uploads); bound SQL parameters only. |
| Secrets at rest | Platform tokens AES-256-GCM; passwords scrypt; links, OAuth tokens, codes and email links stored as SHA-256. |
| Redirects | `safe_next()` allows only same-site relative paths; OAuth `state` + PKCE on every provider flow. |
| Webhooks | Dodo: Standard Webhooks HMAC, 5-minute window, idempotent by event id. Meta deletion: signed_request HMAC. |
| Admin | Hidden (404) from non-admins; super admins from `ADMIN_EMAILS`; every action audit-logged. |
| Logs and traces | Tokens and secrets scrubbed from tool-call arguments, responses and errors. |
| MCP | Bearer OAuth token or link secret; suspended users rejected; plan limits enforced before each call. |

## Performance

- Async end to end: FastAPI + asyncpg with a pooled engine (10 + 5 overflow, pre-ping); no prepared-statement cache
  so it works behind Supabase's pgbouncer.
- Signed-in user loaded once per request in middleware with a 15-second session cache (invalidated on logout).
- Tool services reached over one keep-alive `httpx.AsyncClient`; tool lists cached for 5 minutes.
- Tool-call traces written by a background batch writer, so logging never delays an MCP response.
- Public metadata cached for 60 seconds; responses gzip-compressed; static assets served with cache headers and
  public pages pre-rendered.
- Analytics are single SQL statements over the existing indexes (no N+1).

## Frontend layout

```
frontend/
  src/
    main.tsx, entry-server.tsx     client hydrate / server render (pre-rendering)
    app/                           router, layouts (site, app, admin), providers (React Query, session)
    api/                           fetch client (credentials, CSRF header, typed errors) + query hooks per area
    components/                    UI primitives (Button, Card, Badge, Table, Field, Meter, Tabs, Flash, …)
    features/                      marketing, auth, dashboard, accounts, activity, billing, account, admin, consent
    styles/                        tokens.css (from theme), base.css, components.css
    theme/                         palettes + token derivation (contrast-checked), brand icons
  scripts/prerender.mjs            renders public routes to dist/<route>/index.html
```

Public, pre-rendered routes: `/`, `/pricing`, `/docs`, `/security`, `/privacy`, `/terms`, `/refunds`, `/contact`,
`/data-deletion`. App routes: `/login`, `/signup`, `/forgot`, `/reset`, `/verify`, `/oauth/consent`,
`/dashboard`, `/dashboard/{accounts,activity,activity/:id,billing,account}`, `/admin/*`.
