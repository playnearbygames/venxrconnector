# venxr Ads MCP

A hosted MCP server (SaaS) for Meta Ads and Google Ads, with a public website, paid plans and a full call log.
Users sign up, connect Meta and/or Google Ads, and add **one server URL** to Claude, ChatGPT, Cursor or any MCP client.
Claude and ChatGPT connect with OAuth (a "Connect" button). Cursor, n8n and scripts use a private link or API token.
Every tool call is traced in Postgres: arguments, response, the platform API calls it made, client, account, duration.

```
User ──► website (signup, pricing + Paddle checkout, connect Meta/Google via OAuth, pick ad accounts)
AI client ──POST /mcp (OAuth bearer) or /mcp/vxr_xxx──► plan checks (monthly calls, enabled accounts)
          ──► meta_tools (127.0.0.1:8811) ──► Meta Graph API
          ──► google_tools (127.0.0.1:8812) ──► Google Ads API
          └─► tool_calls (trace: args, response, _upstream_calls, client, account, status success/error/blocked)
```

## What's in the product

| Area | Where | Notes |
|---|---|---|
| Website | `/`, `/pricing`, `/docs`, `/security`, `/privacy`, `/terms`, `/refunds`, `/data-deletion` | `src/pages.ts`. Legal pages are templates: have a lawyer review them. |
| Plans | `src/plans.ts` | Free $0 (50 calls, 1 account), Starter $29 (1,000 / 3), Pro $79 (5,000 / 10), Agency $199 (25,000 / 30). Yearly = 10× monthly. |
| Billing | `src/billing.ts`, `/webhooks/paddle` (default) · `src/revenuecat.ts`, `/webhooks/revenuecat` | **Paddle** (`BILLING_PROVIDER=paddle`, default): Merchant of Record, USD, global tax, overlay checkout, customer portal. RevenueCat (`BILLING_PROVIDER=revenuecat`) is also built, for when mobile apps are added. |
| Plan limits | `src/usage.ts`, `src/mcp/server.ts` | Monthly call quota (calendar month, UTC) and ad-account limit; blocked calls are logged as `blocked` and don't count. |
| MCP OAuth 2.1 | `src/oauthServer.ts` | Dynamic client registration, PKCE, consent screen at `/oauth/consent`, rotating refresh tokens. |
| Call tracing | `/dashboard/activity`, `/admin/calls` | List with filters + per-call trace (arguments, response, upstream API calls). Retention by plan. |
| Google Ads tools | `google_tools/` | 91 tools ported from `venxr_backend-google_ads_mcp_service` (account-access guard and Redis removed, tracing fixed). |
| Meta data deletion | `POST /meta/data-deletion` | Meta's signed_request callback; set it in the Meta app's settings. |

### Billing setup with Paddle (default, `BILLING_PROVIDER=paddle`)
1. Create a Paddle account: sandbox at sandbox-vendors.paddle.com (instant) for testing, vendors.paddle.com for live (needs website review: the pricing, terms, privacy and refund pages are what they check).
2. Developer tools → Authentication: create an API key (`PADDLE_API_KEY`) and a client-side token (`PADDLE_CLIENT_TOKEN`).
3. `npm run paddle:setup` creates the Starter/Pro/Agency products with monthly and yearly USD prices and prints the `PADDLE_PRICE_*` lines for `.env`.
4. Developer tools → Notifications: add `{BASE_URL}/webhooks/paddle` with the `subscription.*` events, and put its secret in `PADDLE_WEBHOOK_SECRET`. Paddle needs a public HTTPS URL for this.
5. Set the default payment link / approved domain to your site, then switch `PADDLE_ENV=production` with live keys.

### Billing with RevenueCat (optional, for mobile apps later)
RevenueCat manages subscriptions; the card payment runs on the processor you connect inside RevenueCat.
**Use Paddle as that processor** if you sell from India: Paddle is the Merchant of Record (it handles tax and invoices).
RevenueCat's own billing (RevenueCat Billing) needs a Stripe account and can't charge customers located in India.

How it works:
- **Checkout:** `/pricing` → `/billing/checkout?plan=pro&interval=year` → RevenueCat Web Purchase Link
  `https://pay.rev.cat/<token>/<user id>?package_id=pro_annual&email=…` → processor checkout → back to `/dashboard/billing?checkout=success`.
- **Plan access:** our users.id is the RevenueCat `app_user_id`. On every webhook (and on return from checkout) we read the
  customer from RevenueCat (`GET /v1/subscribers/{id}`) and store their plan in `subscriptions` (provider `revenuecat`).
  The highest active entitlement wins: `agency` > `pro` > `starter`. Billing issues show as "payment failed"; cancellations
  keep access until the period ends.
- **Manage billing:** opens the customer's `management_url` (Paddle's customer portal, or RevenueCat's for Stripe).
  Plan changes also happen there, so a customer never ends up with two subscriptions.
- **Webhooks:** checked against the Authorization header you set (and the HMAC signature if you set a signing secret),
  stored once per event id, and retried safely if processing failed.

Setup (about 20 minutes):
1. **Paddle:** create a Paddle Billing account (sandbox first: sandbox-vendors.paddle.com). Create three products with
   monthly and yearly USD prices (Starter $29 / $290, Pro $79 / $790, Agency $199 / $1,990) – `npm run paddle:setup` does this.
   Create an API key with the *Customer portal sessions* write permission and no expiry.
2. **RevenueCat → Project → Apps & providers:** add a **Web** config with **Paddle** and paste the Paddle API key.
   Import the six products.
3. **Entitlements:** create `starter`, `pro` and `agency`, and attach each plan's two products.
4. **Offering:** create one offering (make it current) with six packages named `starter_monthly`, `starter_annual`,
   `pro_monthly`, `pro_annual`, `agency_monthly`, `agency_annual`. (Other names work: set `REVENUECAT_PACKAGE_*`.)
5. **Funnels → Purchase Links:** create a link for that offering. Set the success action to
   **Redirect to a custom success page** → `{BASE_URL}/dashboard/billing?checkout=success`.
   Copy the production token from the Share URL (`https://pay.rev.cat/<token>/…`) into `REVENUECAT_PURCHASE_LINK_TOKEN`.
6. **API key:** Project settings → API keys → create a **secret** key (v1) → `REVENUECAT_SECRET_API_KEY`.
7. **Webhook:** Integrations → Webhooks → URL `{BASE_URL}/webhooks/revenuecat`, Authorization header = a long random
   string, also saved as `REVENUECAT_WEBHOOK_AUTH`. Send a test event; `/admin/billing` shows it.
8. **Paddle domain approval** (production only): approve your domain and `pay.rev.cat` in Paddle.
9. Set `BILLING_PROVIDER=revenuecat`, restart, and check **Admin → System → Billing (RevenueCat)**.

Test with sandbox purchases first (`REVENUECAT_ALLOW_SANDBOX=true`, the default outside production). In production,
sandbox purchases never unlock a plan.

## Tools

### Meta tools (86 tools, in `meta_tools/`)

The Meta tools are a Python copy of the company Meta MCP service (`venxr_backend-meta_mcp_service`).
They cover accounts, campaigns, ad sets, ads, creatives, insights, targeting search, audiences, pages and lead forms, **plus create/update tools**.
The write tools create and edit campaigns, ad sets, ads, creatives and budgets, upload images and videos, and set up A/B tests.

```
AI client ──► /mcp/vxr_xxx (this app: checks the link, loads the user's encrypted Meta token, records the call)
          ──► meta_tools helper on 127.0.0.1:8811 (header X-META-TOKEN) ──► Meta Graph API
```

**There's nothing to configure.** The app starts `meta_tools/server.py` itself when it boots. It only listens on `127.0.0.1`, so it can't be reached from outside the machine.

Changes from the company copy:
- the account-access guard (`account_access/`) and Redis were removed;
- the listening host and port come from the app.

Bug fixes in `platforms/meta.py`. These tools fail in the company copy; send the fixes upstream:
- **`meta_search_behaviors`:** it used Graph `type=behaviors`. It now uses `type=adTargetingCategory&class=behaviors`.
- **`meta_search_targeting`:** friendly types like `interests` are now mapped to Graph's types (`adinterest`, `adgeolocation`, the `adTargetingCategory` classes, and so on).
- **`meta_get_custom_audience`:** it no longer requests the retired `subscription_status` field.
- **`meta_get_post_insights`:** it now asks for each metric separately, so one retired metric no longer fails the whole call. Retired ones are listed in `unsupported_metrics`.

How calls are handled:
- **Read vs change.** Each tool gets a `readOnlyHint` / `destructiveHint` from its name, so Claude and ChatGPT ask the user before running a create or update.
- **Responses.** The internal `_upstream_calls` trace is removed from results.
- **Dead tokens.** If Meta rejects the token (codes 102/190/463/467), the connection is marked **Needs reconnect**.
- **Account access.** Which ad accounts the AI can use is decided in Meta's login dialog: the token only reaches what the user shared there.
- **Fallback.** If the helper can't start or crashes, the built-in `meta_get_campaigns` below is offered instead.
- **Permissions.** The write tools need `ads_management`, and the page tools need the `pages_*` permissions, in `META_SCOPES` or your `META_CONFIG_ID` configuration.

One-time setup (needs Python 3.11+): `npm run setup:meta-tools`. It creates `.venv-meta-mcp` and installs `meta_tools/requirements.txt`.
The Dockerfile does this for you.

To pick up fixes from the company repo, copy its `server.py`, `platforms/`, `validators.py`, `healing.py`, `upstream_trace.py` and `constants/` again.
Then remove the guard from `server.py` again: the `account_access` imports, the `_request_user_id` lines, `_selective_ad_accounts` and the `account_access.install(...)` block.

### Built-in tools

| Tool | Status | What it does |
|---|---|---|
| `meta_get_campaigns` (built-in) | Only when the meta_tools helper isn't running | All campaigns across every Meta ad account the user can access, grouped by account. Optional filters: `ad_account_id`, `effective_status`, `max_accounts`, `max_campaigns_per_account`. Read-only. |
| `google_ads_get_campaigns` | On when `ENABLE_GOOGLE=true` | All campaigns across every Google Ads account the user can access. This includes client accounts under manager (MCC) accounts, which are found automatically. Read-only. |

When a user connects Meta, the app also saves the list of ad accounts they shared, so the dashboard can show exactly what the AI can use.
They can update that list with **Refresh accounts**.

If a platform isn't connected, or its token has expired or been revoked, the tool returns a clear message telling the user to (re)connect on the dashboard.

## Stack

- Node 20+ / TypeScript, Express 5, official `@modelcontextprotocol/sdk` (Streamable HTTP, stateless)
- PostgreSQL through `pg`, with plain SQL migrations in [migrations/](migrations/)
- No ORM and no Supabase SDK, so the database layer is just Postgres
- OAuth tokens and MCP links are encrypted at rest (AES-256-GCM). Passwords are hashed with scrypt.

## Setup

### 1. Database (Supabase)
1. Create a Supabase project.
2. Go to **Project Settings → Database → Connection string**.
3. Copy the **Session pooler** URI, or the direct connection URI, into `DATABASE_URL`.
4. Set `DATABASE_SSL=require`.

Migrations run automatically on startup. You can also run `npm run migrate`.

### 2. Meta app
1. Go to developers.facebook.com and create an app of type **Business**.
2. Add the **Facebook Login for Business** product (or Facebook Login) and the **Marketing API** product.
3. Add `{BASE_URL}/oauth/meta/callback` as a valid OAuth redirect URI.
4. Copy the App ID and App Secret into `META_APP_ID` and `META_APP_SECRET`.
5. While the app is in development mode, only app admins and testers can connect. For public users, request **Advanced Access for `ads_read`** through App Review.

### 3. Google Ads (optional, off by default)
Skip this step for the Meta-only launch. To enable Google later, set `ENABLE_GOOGLE=true` and:

1. In Google Cloud Console, enable the **Google Ads API**.
2. Create an **OAuth client (Web application)** with redirect URI `{BASE_URL}/oauth/google/callback`.
3. Copy the client ID and secret into `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`.
4. Get a **developer token** from a Google Ads manager account (Admin → API Center) and set it as `GOOGLE_ADS_DEVELOPER_TOKEN`.
   - A token with *Test access* only works with test accounts. Apply for **Basic access** to use real accounts.
5. The `adwords` scope is sensitive. Real users will see an "unverified app" warning until the OAuth consent screen passes Google verification.

### 4. Run
```bash
cp .env.example .env      # fill it in; generate ENCRYPTION_KEY with the command in the file
npm install
npm run setup:meta-tools  # once: Python venv for the Meta tools (needs Python 3.11+)
npm run dev               # http://localhost:3000
```

Production:
```bash
npm run build && npm start
# or: docker build -t venxr-ads-mcp . && docker run --env-file .env -p 3000:3000 venxr-ads-mcp
```

Deploy behind HTTPS on any Node host (Render, Railway, Fly, a VM, etc.).
Set `BASE_URL` to the public URL and `NODE_ENV=production`.

## Connecting AI clients

The dashboard and `/docs` show step-by-step instructions:

- **Claude**: Settings → Connectors → Add custom connector → paste `{BASE_URL}/mcp` → Connect (OAuth). Claude Code: `claude mcp add --transport http venxr-ads {BASE_URL}/mcp`, then `/mcp` → Authenticate.
- **ChatGPT**: Settings → Apps & Connectors → Advanced → Developer mode → Create. Paste `{BASE_URL}/mcp` and choose **OAuth**.
- **Gemini CLI**: add `{"mcpServers":{"venxr-ads":{"httpUrl":"<private link>"}}}` to `~/.gemini/settings.json`.
- **Cursor / VS Code**: add `{"mcpServers":{"venxr-ads":{"url":"<private link>"}}}`.
- **Header auth**: send `POST /mcp` with `Authorization: Bearer vxr_...`.

OAuth needs a public HTTPS `BASE_URL` for Claude.ai and ChatGPT (their servers call your `/token` endpoint); localhost only works with local clients like Claude Code.

## Tool-call tracking

Every call writes a row to `tool_calls`: user, auth kind (`link`/`oauth`) and OAuth client name, tool, platform, ad account, status (`success`/`error`/`blocked`), duration, arguments, a truncated and secret-scrubbed response, `upstream_calls` (each Graph / Google Ads API request the tool made, tokens redacted), client user-agent and a request id.

Where to see usage:
- **Users**: `/dashboard` (plan meter, recent calls) and `/dashboard/activity` (filterable log, click a row for the full trace). History shown: Free 7 days, Starter 30, Pro 90, Agency 365. Rows older than 400 days are purged daily.
- **Admins**: emails listed in `ADMIN_EMAILS` (or users with `is_admin = true`) get `/admin` (users, plans, approximate MRR) and `/admin/calls` (every call across users).
- **SQL**: query the `tool_call_daily_usage` view, for example:
  ```sql
  select u.email, sum(calls) from tool_call_daily_usage d join users u on u.id = d.user_id
  where day >= date_trunc('month', now()) group by 1;
  ```

## Moving off Supabase to plain Postgres

Nothing in the code is Supabase-specific. The only Supabase-aware piece is the RLS lines in the migration, which are standard Postgres and harmless elsewhere.

```bash
pg_dump "$SUPABASE_URL" --no-owner --no-privileges -n public -Fc -f venxr.dump
pg_restore --no-owner -d "$NEW_POSTGRES_URL" venxr.dump
```

Then update `DATABASE_URL` and `DATABASE_SSL` and restart.
Keep the same `ENCRYPTION_KEY`, otherwise stored tokens and links can't be decrypted.

## Security notes

- The MCP link is a bearer secret. Anyone who has it can read that user's campaigns. Users can **Regenerate** it on the dashboard, which immediately revokes the old one.
- Session cookies are `HttpOnly` and `SameSite=Lax`, which blocks cross-site form POSTs. OAuth uses a random `state` checked on the callback.
- MCP OAuth: access tokens last 1 hour, refresh tokens 90 days and rotate on every use; tokens and codes are stored as SHA-256 hashes. Users can revoke an app on the dashboard.
- Login and signup are rate-limited (20 attempts / 15 minutes per IP). Security headers (nosniff, frame deny, HSTS in production) are set on every response.
- Paddle webhooks are verified with HMAC-SHA256 and a 5-minute timestamp window; events are stored once (idempotent).
- If you use Supabase, set `DATABASE_SSL=require`.

## Project layout

```
migrations/001_init.sql      schema: users, sessions, connections, mcp_tokens, tool_calls (+ usage view)
src/index.ts                 server bootstrap (runs migrations, mounts routes)
migrations/003_*.sql         subscriptions, billing_events, oauth_*, tool_calls trace columns, deletion_requests
src/mcp/route.ts             /mcp endpoint (Streamable HTTP, auth by OAuth bearer or link secret)
src/mcp/server.ts            tool list/call handlers (Meta + Google toolkit proxy, built-in fallbacks), plan checks, tracing
src/mcp/metaUpstream.ts      client for both tool helpers (tools/list cache, tools/call, result cleanup, _upstream_calls)
src/metaMcpProcess.ts        starts/stops/restarts the meta_tools and google_tools helper processes
src/oauthServer.ts           MCP OAuth 2.1 authorization server (DCR, PKCE, consent, token rotation)
src/plans.ts                 plans, limits, Paddle price IDs
src/billing.ts               Paddle webhooks, subscriptions, customer portal, plan changes
src/usage.ts                 quotas, ad-account selection, call log queries, secret scrubbing
src/pages.ts                 public website (landing, pricing, docs, security, legal, consent)
src/appPages.ts              accounts, activity + call trace, billing pages
meta_tools/                  the Meta tools (Python, FastMCP)
google_tools/                the 91 Google Ads tools (Python, FastMCP, google-ads client)
scripts/paddle-setup.mjs     creates Paddle products and prices
src/providers/meta.ts        Meta OAuth + Graph API (ad accounts, campaigns)
src/providers/google.ts      Google OAuth + Google Ads API (account discovery incl. MCC, campaigns)
src/routes/web.ts            signup/login/dashboard/admin
src/routes/oauth.ts          connect + callback for Meta and Google
src/repo.ts                  all SQL queries
src/views.ts                 HTML pages
```
