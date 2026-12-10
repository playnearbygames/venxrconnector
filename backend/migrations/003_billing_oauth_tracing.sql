-- Billing (Paddle), MCP OAuth 2.1 (Claude / ChatGPT "Connect" button), richer tool-call tracing,
-- per-plan ad-account selection and Meta data-deletion requests.

-- ---------- Billing ----------
create table if not exists subscriptions (
  id                       uuid primary key default gen_random_uuid(),
  user_id                  uuid not null references users(id) on delete cascade,
  provider                 text not null default 'paddle',
  provider_customer_id     text,
  provider_subscription_id text not null unique,
  plan                     text not null,                 -- starter | pro | agency
  billing_interval         text not null default 'month', -- month | year
  status                   text not null,                 -- active | trialing | past_due | paused | canceled
  current_period_start     timestamptz,
  current_period_end       timestamptz,
  cancel_at_period_end     boolean not null default false,
  raw                      jsonb,
  created_at               timestamptz not null default now(),
  updated_at               timestamptz not null default now()
);
create index if not exists subscriptions_user_idx on subscriptions(user_id, updated_at desc);

-- Every webhook we receive, for idempotency and debugging.
create table if not exists billing_events (
  id          bigint generated always as identity primary key,
  provider    text not null,
  event_id    text not null,
  event_type  text not null,
  payload     jsonb not null,
  processed   boolean not null default false,
  error       text,
  received_at timestamptz not null default now(),
  unique (provider, event_id)
);

-- ---------- MCP OAuth 2.1 ----------
create table if not exists oauth_clients (
  client_id          text primary key,
  client_secret_hash text,
  info               jsonb not null,         -- full RFC 7591 client metadata as registered
  created_at         timestamptz not null default now()
);

-- An authorization request waiting for the user to log in and approve.
create table if not exists oauth_requests (
  id         text primary key,
  client_id  text not null references oauth_clients(client_id) on delete cascade,
  params     jsonb not null,                  -- redirect_uri, state, scopes, code_challenge, resource
  expires_at timestamptz not null
);

create table if not exists oauth_codes (
  code_hash      text primary key,
  client_id      text not null references oauth_clients(client_id) on delete cascade,
  user_id        uuid not null references users(id) on delete cascade,
  redirect_uri   text not null,
  code_challenge text not null,
  scopes         text,
  resource       text,
  expires_at     timestamptz not null,
  used_at        timestamptz
);

create table if not exists oauth_tokens (
  id                 uuid primary key default gen_random_uuid(),
  client_id          text not null references oauth_clients(client_id) on delete cascade,
  user_id            uuid not null references users(id) on delete cascade,
  access_hash        text not null unique,
  refresh_hash       text unique,
  scopes             text,
  resource           text,
  access_expires_at  timestamptz not null,
  refresh_expires_at timestamptz,
  revoked_at         timestamptz,
  last_used_at       timestamptz,
  created_at         timestamptz not null default now()
);
create index if not exists oauth_tokens_user_idx on oauth_tokens(user_id) where revoked_at is null;

-- ---------- Tool-call tracing ----------
alter table tool_calls drop constraint if exists tool_calls_status_check;
alter table tool_calls add constraint tool_calls_status_check check (status in ('success', 'error', 'blocked'));
alter table tool_calls add column if not exists request_id      text;
alter table tool_calls add column if not exists auth_kind       text;  -- link | oauth
alter table tool_calls add column if not exists oauth_token_id  uuid references oauth_tokens(id) on delete set null;
alter table tool_calls add column if not exists oauth_client    text;  -- client_name from registration (e.g. "Claude")
alter table tool_calls add column if not exists account_id      text;  -- ad account / customer the call targeted, when known
alter table tool_calls add column if not exists response_body   jsonb; -- truncated, secrets scrubbed
alter table tool_calls add column if not exists upstream_calls  jsonb; -- Graph / Google Ads API calls the tool made
alter table tool_calls add column if not exists response_bytes  integer;
create index if not exists tool_calls_user_status_idx on tool_calls(user_id, status, created_at desc);
create index if not exists tool_calls_platform_idx on tool_calls(platform, created_at desc);

-- ---------- Meta data deletion callback ----------
create table if not exists deletion_requests (
  confirmation_code text primary key,
  platform          text not null,
  external_user_id  text not null,
  status            text not null default 'completed',
  created_at        timestamptz not null default now()
);

alter table subscriptions    enable row level security;
alter table billing_events   enable row level security;
alter table oauth_clients    enable row level security;
alter table oauth_requests   enable row level security;
alter table oauth_codes      enable row level security;
alter table oauth_tokens     enable row level security;
alter table deletion_requests enable row level security;
