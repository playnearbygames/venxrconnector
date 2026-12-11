-- Display & Video 360 joins Meta and Google Ads as a connectable platform.
alter table connections drop constraint if exists connections_platform_check;
alter table connections add constraint connections_platform_check check (platform in ('meta', 'google', 'dv360'));
