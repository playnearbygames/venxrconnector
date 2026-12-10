-- Sign-in methods beyond email + password: social identities, email verification, password reset.

-- Accounts created through Google / GitHub / … have no password until the user sets one.
alter table users alter column password_hash drop not null;
alter table users add column if not exists email_verified_at timestamptz;
alter table users add column if not exists name              text;
alter table users add column if not exists avatar_url        text;

-- One row per linked social login. A user can have several (Google + GitHub …).
create table if not exists auth_identities (
  id               uuid primary key default gen_random_uuid(),
  user_id          uuid not null references users(id) on delete cascade,
  provider         text not null,          -- google | github | microsoft | facebook | linkedin
  provider_user_id text not null,          -- the provider's stable id ("sub")
  email            text,
  created_at       timestamptz not null default now(),
  last_login_at    timestamptz,
  unique (provider, provider_user_id),
  unique (user_id, provider)
);
create index if not exists auth_identities_user_idx on auth_identities(user_id);

-- Single-use links sent by email (password reset, email verification). Stored as SHA-256 hashes.
create table if not exists email_tokens (
  token_hash text primary key,
  user_id    uuid not null references users(id) on delete cascade,
  purpose    text not null check (purpose in ('reset', 'verify')),
  email      text not null,
  expires_at timestamptz not null,
  used_at    timestamptz,
  created_at timestamptz not null default now()
);
create index if not exists email_tokens_user_idx on email_tokens(user_id, purpose);

alter table auth_identities enable row level security;
alter table email_tokens    enable row level security;
