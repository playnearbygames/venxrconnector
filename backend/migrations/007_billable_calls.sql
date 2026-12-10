-- Every tool call is logged; `billable` says whether it counts against the plan's monthly quota.
-- Billable: the tool ran against the platform (success, or an error the platform returned).
-- Not billable: refused before running (plan limit, platform not connected or needing reconnect, invalid
-- arguments, tool service unavailable). Decided in one place: app/metering/meter.py.
alter table tool_calls add column if not exists billable boolean;
update tool_calls set billable = (status <> 'blocked') where billable is null;
alter table tool_calls alter column billable set default false;
alter table tool_calls alter column billable set not null;
create index if not exists tool_calls_billable_idx on tool_calls(user_id, created_at desc) where billable;
