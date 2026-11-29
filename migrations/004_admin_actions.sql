-- Admin actions: suspending users, a permanent audit log of every admin action.

alter table users add column if not exists suspended_at     timestamptz;
alter table users add column if not exists suspended_reason text;

create table if not exists admin_actions (
  id             bigint generated always as identity primary key,
  admin_user_id  uuid references users(id) on delete set null,
  admin_email    text not null,
  target_user_id uuid references users(id) on delete set null,
  target_email   text,
  action         text not null,
  details        jsonb not null default '{}'::jsonb,
  created_at     timestamptz not null default now()
);
create index if not exists admin_actions_target_idx on admin_actions(target_user_id, created_at desc);
create index if not exists admin_actions_created_idx on admin_actions(created_at desc);

alter table admin_actions enable row level security;
