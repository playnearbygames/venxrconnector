"""Read-only analytics behind the admin API. Everything is computed on request from users, connections,
subscriptions, oauth_* and tool_calls; no extra tables. Independent queries run concurrently in their own
sessions (capped per request so one admin page can't drain the pool)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import fetch_all, fetch_one
from app.mcp import tools_client
from app.services import plans
from app.services.activity import concurrent_reads
from app.services.plans import PLANS
from app.services.usage import BILLED_THIS_MONTH_SQL, MONTH_START_SQL

LIVE = ("active", "trialing", "past_due")
_MONTH_START = MONTH_START_SQL
# Which user a billing event belongs to: Dodo metadata, our checkout record, legacy Paddle custom_data.
_EVENT_USER = (
    "coalesce(e.payload->'data'->'metadata'->>'user_id', e.payload->>'user_id', "
    "e.payload->'data'->'custom_data'->>'user_id')"
)


def monthly_price(plan_id: str, interval: str) -> float:
    p = PLANS.get(plan_id)  # type: ignore[call-overload]
    if not p:
        return 0
    return p.yearly / 12 if interval == "year" else p.monthly


def client_name(user_agent: str | None) -> str:
    """A readable AI-client name guessed from the user agent."""
    if not user_agent:
        return "Unknown"
    ua = user_agent.lower()
    for needles, name in (
        (("claude",), "Claude"),
        (("openai", "chatgpt"), "ChatGPT"),
        (("gemini", "google"), "Gemini"),
        (("cursor",), "Cursor"),
        (("vscode", "code"), "VS Code"),
        (("curl",), "curl"),
        (("node", "python"), "API client"),
    ):
        if any(n in ua for n in needles):
            return name
    return user_agent[:24]


def is_super_email(email: str) -> bool:
    """Super admins are listed in ADMIN_EMAILS; the panel can't demote, suspend or delete them."""
    return email.lower() in get_settings().admin_email_list


def _now() -> datetime:
    return datetime.now(UTC)


# ============================================================================
# Overview
# ============================================================================

_KPI_SQL = """
select
  (select count(*) from users)::int as users,
  (select count(*) from users where created_at > now() - interval '7 days')::int as signups7,
  (select count(*) from users where created_at > now() - interval '30 days')::int as signups30,
  (select count(distinct user_id) from tool_calls where created_at > now() - interval '1 day')::int as dau,
  (select count(distinct user_id) from tool_calls where created_at > now() - interval '7 days')::int as wau,
  (select count(distinct user_id) from tool_calls where created_at > now() - interval '30 days')::int as mau,
  (select count(distinct user_id) from connections)::int as connected_users,
  (select count(distinct user_id) from connections where platform = 'meta')::int as meta_users,
  (select count(distinct user_id) from connections where platform = 'google')::int as google_users,
  (select count(*) from connections where status = 'needs_reconnect')::int as needs_reconnect,
  (select count(*) from connections
     where token_expires_at between now() and now() + interval '7 days')::int as expiring7,
  (select count(distinct user_id) from oauth_tokens where revoked_at is null and refresh_expires_at > now())::int
     as oauth_users,
  (select count(distinct user_id) from mcp_tokens where revoked_at is null and last_used_at is not null)::int
     as link_users,
  (select count(*) from tool_calls where created_at > date_trunc('day', now()))::int as calls_today,
  (select count(*) from tool_calls where created_at > now() - interval '7 days')::int as calls7,
  (select count(*) from tool_calls where created_at > now() - interval '30 days')::int as calls30,
  (select count(*) from tool_calls where created_at > now() - interval '30 days' and status = 'error')::int as errors30,
  (select count(*) from tool_calls where created_at > now() - interval '30 days' and status = 'blocked')::int
     as blocked30,
  (select percentile_cont(0.95) within group (order by duration_ms) from tool_calls
     where created_at > now() - interval '7 days' and status <> 'blocked')::int as p95_7
"""

# Latest subscription per user; comp ('manual') and one-time periods past their end count as expired.
_PLAN_MIX_SQL = """
select plan, billing_interval, provider,
       case when provider in ('manual', 'dodo_once') and current_period_end < now() then 'expired' else status end
         as status,
       count(*)::int as n
  from (select distinct on (user_id) * from subscriptions order by user_id, updated_at desc) s
 group by 1, 2, 3, 4
"""

_SERIES_SQL = """
select to_char(d.day, 'YYYY-MM-DD') as day,
       count(t.id) filter (where t.status = 'success')::int as success,
       count(t.id) filter (where t.status = 'error')::int as error,
       count(t.id) filter (where t.status = 'blocked')::int as blocked,
       count(distinct t.user_id)::int as users
  from generate_series(current_date - 29, current_date, interval '1 day') d(day)
  left join tool_calls t on t.created_at >= d.day and t.created_at < d.day + interval '1 day'
 group by d.day order by d.day
"""

_SIGNUPS_SQL = """
select to_char(d.day, 'YYYY-MM-DD') as day, count(u.id)::int as n
  from generate_series(current_date - 29, current_date, interval '1 day') d(day)
  left join users u on u.created_at >= d.day and u.created_at < d.day + interval '1 day'
 group by d.day order by d.day
"""

_TOP_USERS_SQL = """
select u.id::text as id, u.email, count(*)::int as calls, count(*) filter (where t.status = 'error')::int as errors,
       max(t.created_at) as last_call
  from tool_calls t join users u on u.id = t.user_id
 where t.created_at > now() - interval '30 days' group by u.id order by calls desc limit 8
"""

_TOP_TOOLS_SQL = """
select tool_name, count(*)::int as calls, count(*) filter (where status = 'error')::int as errors,
       percentile_cont(0.95) within group (order by duration_ms)::int as p95
  from tool_calls where created_at > now() - interval '30 days' group by 1 order by 2 desc limit 8
"""

_ERRORS_SQL = """
select t.id::text as id, u.email, t.tool_name, t.error_message, t.created_at
  from tool_calls t left join users u on u.id = t.user_id
 where t.status = 'error' order by t.created_at desc limit 8
"""


def summarize_plan_mix(rows: list[dict[str, Any]], users: int) -> dict[str, Any]:
    """MRR and plan counts from the latest subscription per user. Comp ('manual') plans and expired periods
    don't count as revenue."""
    mrr = 0.0
    paying = comped = past_due = 0
    counts: dict[str, int] = {"free": 0, "starter": 0, "pro": 0, "agency": 0}
    for s in rows:
        if s["status"] == "past_due":
            past_due += s["n"]
        if s["status"] not in LIVE:
            continue
        counts[s["plan"]] = counts.get(s["plan"], 0) + s["n"]
        if s["provider"] == "manual":
            comped += s["n"]
        else:
            mrr += monthly_price(s["plan"], s["billing_interval"]) * s["n"]
            paying += s["n"]
    counts["free"] = max(0, users - paying - comped)
    return {"mrr": round(mrr), "paying": paying, "comped": comped, "past_due": past_due, "plan_counts": counts}


async def client_breakdown(db: AsyncSession, days: int) -> list[dict[str, Any]]:
    """Calls grouped by AI client (OAuth client name, else a name guessed from the user agent)."""
    rows = await fetch_all(
        db,
        """select auth_kind, oauth_client, client_user_agent, count(*)::int as calls,
                  count(distinct user_id)::int as users
             from tool_calls where created_at > now() - make_interval(days => :days)
            group by 1, 2, 3 order by 4 desc limit 300""",
        {"days": days},
    )
    by: dict[str, dict[str, Any]] = {}
    for r in rows:
        name = r["oauth_client"] or client_name(r["client_user_agent"])
        e = by.setdefault(name, {"client": name, "calls": 0, "oauth": 0, "link": 0})
        e["calls"] += r["calls"]
        e["oauth" if r["auth_kind"] == "oauth" else "link"] += r["calls"]
    return sorted(by.values(), key=lambda e: -e["calls"])


async def users_near_limit(db: AsyncSession) -> list[dict[str, Any]]:
    """Users at 80%+ of their monthly call quota: the best upgrade prospects."""
    rows = await fetch_all(
        db,
        f"""select u.id::text as id, u.email, s.plan,
                   coalesce(t.used, 0)::int as used
              from users u
              left join lateral (select plan from subscriptions
                                  where user_id = u.id and status in ('active', 'trialing', 'past_due')
                                    and (provider not in ('manual', 'dodo_once') or current_period_end is null
                                         or current_period_end > now())
                                  order by updated_at desc limit 1) s on true
              join lateral (select count(*) as used from tool_calls
                             where user_id = u.id and {BILLED_THIS_MONTH_SQL}) t
                on t.used > 0""",
    )
    out = []
    for r in rows:
        p = plans.plan(r["plan"])
        pct = round(r["used"] / p.calls * 100)
        if pct >= 80:
            out.append({**r, "plan": p.id, "limit": p.calls, "pct": pct})
    return sorted(out, key=lambda r: -r["pct"])[:10]


async def overview() -> dict[str, Any]:
    """KPIs, revenue, 30-day series and the lists on the admin home page."""
    k, mix, series, signups, top_users, top_tools, clients, errors, near = await concurrent_reads(
        lambda db: fetch_one(db, _KPI_SQL),
        lambda db: fetch_all(db, _PLAN_MIX_SQL),
        lambda db: fetch_all(db, _SERIES_SQL),
        lambda db: fetch_all(db, _SIGNUPS_SQL),
        lambda db: fetch_all(db, _TOP_USERS_SQL),
        lambda db: fetch_all(db, _TOP_TOOLS_SQL),
        lambda db: client_breakdown(db, 30),
        lambda db: fetch_all(db, _ERRORS_SQL),
        users_near_limit,
    )
    kpis = k or {}
    return {
        "kpis": kpis,
        **summarize_plan_mix(mix, kpis.get("users", 0)),
        "series": series,
        "signups": signups,
        "top_users": top_users,
        "top_tools": top_tools,
        "clients": clients,
        "errors": errors,
        "near_limit": near,
    }


# ============================================================================
# Users
# ============================================================================

_USERS_SQL = f"""
select u.id::text as id, u.email, u.created_at, u.is_admin, u.suspended_at,
       s.plan, s.status as sub_status, s.billing_interval, s.provider as sub_provider, s.current_period_end as sub_end,
       coalesce((select json_agg(json_build_object(
           'platform', c.platform, 'status', c.status, 'name', c.external_account_name,
           'accounts', jsonb_array_length(coalesce(c.metadata->'ad_accounts', '[]'::jsonb))) order by c.platform)
         from connections c where c.user_id = u.id), '[]') as conns,
       coalesce(t.calls_month, 0) as calls_month, coalesce(t.calls_total, 0) as calls_total,
       coalesce(t.errors_30, 0) as errors_30, t.last_call,
       (select count(distinct client_id) from oauth_tokens o
         where o.user_id = u.id and o.revoked_at is null and o.refresh_expires_at > now())::int as oauth_apps,
       (select max(last_used_at) from mcp_tokens m where m.user_id = u.id) as link_last_used
  from users u
  left join lateral (select plan, status, billing_interval, provider, current_period_end from subscriptions
                      where user_id = u.id and (provider <> 'manual' or status <> 'canceled')
                      order by updated_at desc limit 1) s on true
  left join lateral (
    select count(*) filter (where {BILLED_THIS_MONTH_SQL})::int as calls_month,
           count(*)::int as calls_total,
           count(*) filter (where status = 'error' and created_at > now() - interval '30 days')::int as errors_30,
           max(created_at) as last_call
      from tool_calls where user_id = u.id) t on true
 order by u.created_at desc
"""


def _user_row(r: dict[str, Any]) -> dict[str, Any]:
    end = r["sub_end"]
    expired = r["sub_provider"] in ("manual", "dodo_once") and end is not None and end < _now()
    live = r["sub_status"] in LIVE and not expired
    p = plans.plan(r["plan"] if live else None)
    return {
        **r,
        "plan": p.id,
        "comp": bool(live and r["sub_provider"] == "manual"),
        "is_super": is_super_email(r["email"]),
        "limit": p.calls,
        "pct": round(r["calls_month"] / p.calls * 100),
    }


def _keep(u: dict[str, Any], f: dict[str, str | None]) -> bool:
    month_ago = _now() - timedelta(days=30)
    recent = u["last_call"] is not None and u["last_call"] > month_ago
    state = f.get("state")
    checks = (
        not f.get("q") or (f["q"] or "").lower() in u["email"],
        not f.get("plan") or u["plan"] == f["plan"],
        f.get("platform") != "none" or not u["conns"],
        f.get("platform") in (None, "none") or any(c["platform"] == f["platform"] for c in u["conns"]),
        state != "active" or recent,
        state != "inactive" or not recent,
        state != "near" or u["pct"] >= 80,
        state != "reconnect" or any(c["status"] != "active" for c in u["conns"]),
        state != "suspended" or u["suspended_at"] is not None,
        state != "comp" or u["comp"],
    )
    return all(checks)


_SORTS = {
    "calls": lambda u: -u["calls_month"],
    "total": lambda u: -u["calls_total"],
    "last": lambda u: -(u["last_call"].timestamp() if u["last_call"] else 0),
}


async def users(db: AsyncSession, f: dict[str, str | None]) -> dict[str, Any]:
    """All users with plan, connections and usage; filtered and sorted, at most 500 rows."""
    everyone = [_user_row(r) for r in await fetch_all(db, _USERS_SQL)]
    rows = [u for u in everyone if _keep(u, f)]
    if f.get("sort") in _SORTS:
        rows.sort(key=_SORTS[f["sort"]])  # type: ignore[index]
    month_ago = _now() - timedelta(days=30)
    summary = {
        "total": len(everyone),
        "paying": sum(1 for u in everyone if u["plan"] != "free"),
        "connected": sum(1 for u in everyone if u["conns"]),
        "active30": sum(1 for u in everyone if u["last_call"] and u["last_call"] > month_ago),
        "reconnect": sum(1 for u in everyone if any(c["status"] != "active" for c in u["conns"])),
    }
    return {"rows": rows[:500], "matched": len(rows), "summary": summary}


async def user_detail(db: AsyncSession, user_id: uuid.UUID) -> dict[str, Any] | None:
    """Everything about one user: subscriptions, connections, links, apps, usage, billing events, audit log."""
    user = await fetch_one(
        db,
        """select id::text as id, email, name, created_at, is_admin, suspended_at, suspended_reason,
                  email_verified_at from users where id = :id""",
        {"id": user_id},
    )
    if user is None:
        return None
    p = {"id": user_id, "sid": str(user_id)}
    results = await concurrent_reads(
        *(lambda d, sql=sql: fetch_all(d, sql, p) for sql in _DETAIL_LISTS.values()),
        lambda d: fetch_one(d, _DETAIL_TOTALS, p),
    )
    detail = dict(zip(_DETAIL_LISTS.keys(), results[:-1], strict=True))
    totals = results[-1] or {"total": 0, "month": 0, "errors30": 0}
    by_client: dict[str, int] = {}
    for c in detail.pop("client_rows"):
        name = c["oauth_client"] or client_name(c["client_user_agent"])
        by_client[name] = by_client.get(name, 0) + c["calls"]
    live = next((s for s in detail["subs"] if _grants_access(s)), None)
    return {
        "user": {**user, "is_super": is_super_email(user["email"])},
        "plan": plans.plan(live["plan"] if live else None).id,
        "comp": live if live and live["provider"] == "manual" else None,
        **detail,
        "totals": totals,
        "clients": sorted(({"client": k, "calls": v} for k, v in by_client.items()), key=lambda c: -c["calls"]),
    }


def _grants_access(s: dict[str, Any]) -> bool:
    end = s["current_period_end"]
    return s["status"] in LIVE and not (s["provider"] in ("manual", "dodo_once") and end is not None and end < _now())


_DETAIL_LISTS = {
    "subs": """select id::text as id, provider, plan, billing_interval, status, current_period_start,
                      current_period_end, cancel_at_period_end, provider_subscription_id, provider_customer_id,
                      raw->>'reason' as reason, raw->>'granted_by' as granted_by, created_at, updated_at
                 from subscriptions where user_id = :id order by updated_at desc""",
    "connections": """select id::text as id, platform, external_account_id, external_account_name, status, last_error,
                             scopes, token_expires_at, created_at, updated_at,
                             jsonb_array_length(coalesce(metadata->'ad_accounts', '[]'::jsonb))::int as accounts,
                             metadata->>'accounts_synced_at' as synced_at
                        from connections where user_id = :id order by platform""",
    "links": """select id::text as id, created_at, last_used_at, revoked_at from mcp_tokens
                 where user_id = :id order by created_at desc""",
    "apps": """select c.info->>'client_name' as client_name, t.client_id, min(t.created_at) as first_at,
                      max(t.last_used_at) as last_used_at,
                      bool_or(t.revoked_at is null and t.refresh_expires_at > now()) as active
                 from oauth_tokens t join oauth_clients c on c.client_id = t.client_id
                where t.user_id = :id group by 1, 2 order by max(t.created_at) desc""",
    "daily": """select to_char(d.day, 'YYYY-MM-DD') as day,
                       count(t.id) filter (where t.status = 'success')::int as success,
                       count(t.id) filter (where t.status = 'error')::int as error,
                       count(t.id) filter (where t.status = 'blocked')::int as blocked
                  from generate_series(current_date - 29, current_date, interval '1 day') d(day)
                  left join tool_calls t on t.user_id = :id and t.created_at >= d.day
                       and t.created_at < d.day + interval '1 day'
                 group by d.day order by d.day""",
    "tools": """select tool_name, count(*)::int as calls, count(*) filter (where status = 'error')::int as errors
                  from tool_calls where user_id = :id and created_at > now() - interval '30 days'
                 group by 1 order by 2 desc limit 10""",
    "client_rows": """select auth_kind, oauth_client, client_user_agent, count(*)::int as calls
                        from tool_calls where user_id = :id and created_at > now() - interval '30 days'
                       group by 1, 2, 3 order by 4 desc limit 50""",
    "accounts": """select account_id, platform, count(*)::int as calls, max(created_at) as last_call
                     from tool_calls where user_id = :id and account_id is not null
                    group by 1, 2 order by 3 desc limit 10""",
    "recent": """select id::text as id, tool_name, status, duration_ms, created_at, error_message
                   from tool_calls where user_id = :id order by created_at desc limit 15""",
    "events": f"""select e.event_type, e.received_at, e.processed, e.error from billing_events e
                   where {_EVENT_USER} = :sid order by e.received_at desc limit 15""",
    "audit": """select admin_email, action, details, created_at from admin_actions
                 where target_user_id = :id order by created_at desc limit 50""",
}

_DETAIL_TOTALS = f"""
select count(*)::int as total,
       count(*) filter (where {BILLED_THIS_MONTH_SQL})::int as month,
       count(*) filter (where status = 'error' and created_at > now() - interval '30 days')::int as errors30
  from tool_calls where user_id = :id
"""


# ============================================================================
# Connections
# ============================================================================


async def connections(db: AsyncSession, platform: str | None, status: str | None) -> dict[str, Any]:
    """Every connection with its owner; filtered by platform and status ('expiring' = token ends within 7 days)."""
    rows = await fetch_all(
        db,
        """select c.id::text as id, c.user_id::text as user_id, u.email, c.platform, c.external_account_name, c.status,
                  c.last_error, c.token_expires_at, c.created_at, c.updated_at,
                  jsonb_array_length(coalesce(c.metadata->'ad_accounts', '[]'::jsonb))::int as accounts,
                  case when jsonb_typeof(c.metadata->'enabled_accounts') = 'array'
                       then jsonb_array_length(c.metadata->'enabled_accounts')::int end as enabled
             from connections c join users u on u.id = c.user_id order by c.updated_at desc""",
    )
    now = _now()
    soon = now + timedelta(days=7)

    def expiring(r: dict[str, Any]) -> bool:
        return r["token_expires_at"] is not None and now < r["token_expires_at"] < soon

    shown = [
        r
        for r in rows
        if (not platform or r["platform"] == platform)
        and (not status or (expiring(r) if status == "expiring" else r["status"] == status))
    ]
    summary = {
        p: {
            "total": sum(1 for r in rows if r["platform"] == p),
            "needs_reconnect": sum(1 for r in rows if r["platform"] == p and r["status"] != "active"),
        }
        for p in ("meta", "google")
    }
    return {"rows": shown, "summary": {**summary, "expiring7": sum(1 for r in rows if expiring(r))}}


# ============================================================================
# Usage
# ============================================================================


async def usage(days: int) -> dict[str, Any]:
    """Tool calls by tool, platform, hour of day (UTC), AI client and status."""
    p = {"days": days}
    tools, platforms, hours, clients, statuses = await concurrent_reads(
        lambda db: fetch_all(
            db,
            """select tool_name, platform, count(*)::int as calls, count(distinct user_id)::int as users,
                      count(*) filter (where status = 'error')::int as errors,
                      count(*) filter (where status = 'blocked')::int as blocked,
                      avg(duration_ms)::int as avg_ms,
                      percentile_cont(0.95) within group (order by duration_ms)::int as p95
                 from tool_calls where created_at > now() - make_interval(days => :days)
                group by 1, 2 order by 3 desc limit 60""",
            p,
        ),
        lambda db: fetch_all(
            db,
            """select coalesce(platform, 'other') as platform, count(*)::int as calls,
                      count(distinct user_id)::int as users, count(*) filter (where status = 'error')::int as errors
                 from tool_calls where created_at > now() - make_interval(days => :days) group by 1 order by 2 desc""",
            p,
        ),
        lambda db: fetch_all(
            db,
            """select h.hour, coalesce(c.calls, 0)::int as calls
                 from generate_series(0, 23) h(hour)
                 left join (select extract(hour from created_at at time zone 'utc')::int as hour, count(*) as calls
                              from tool_calls where created_at > now() - make_interval(days => :days) group by 1) c
                   on c.hour = h.hour
                order by h.hour""",
            p,
        ),
        lambda db: client_breakdown(db, days),
        lambda db: fetch_all(
            db,
            """select status, count(*)::int as calls from tool_calls
                where created_at > now() - make_interval(days => :days) group by 1""",
            p,
        ),
    )
    return {
        "days": days,
        "tools": tools,
        "platforms": platforms,
        "hours": hours,
        "clients": clients,
        "statuses": statuses,
    }


# ============================================================================
# Billing
# ============================================================================


# Every subscription that grants access right now (comp and one-time periods stop at their end date),
# grouped for revenue: computed over all rows, not just the listed ones.
_LIVE_GROUPS_SQL = """
select plan, billing_interval, provider = 'manual' as comp, count(*)::int as n
  from subscriptions
 where status in ('active', 'trialing', 'past_due')
   and (provider not in ('manual', 'dodo_once') or current_period_end is null or current_period_end > now())
 group by 1, 2, 3
"""


def revenue(groups: list[dict[str, Any]]) -> dict[str, Any]:
    """MRR by plan from live subscription groups. Comp ('manual') plans count as comped, not revenue."""
    by_plan: dict[str, dict[str, float]] = {}
    comped = 0
    for g in groups:
        if g["comp"]:
            comped += g["n"]
            continue
        e = by_plan.setdefault(g["plan"], {"subs": 0, "mrr": 0.0})
        e["subs"] += g["n"]
        e["mrr"] += monthly_price(g["plan"], g["billing_interval"]) * g["n"]
    return {
        "mrr": round(sum(e["mrr"] for e in by_plan.values())),
        "by_plan": [{"plan": k, "subs": int(v["subs"]), "mrr": round(v["mrr"])} for k, v in by_plan.items()],
        "live": int(sum(e["subs"] for e in by_plan.values())),
        "comped": comped,
    }


async def billing() -> dict[str, Any]:
    """Latest subscriptions, MRR by plan, recent webhooks and churn. Comp plans and expired periods aren't revenue."""
    subs, groups, events, churn = await concurrent_reads(
        lambda db: fetch_all(
            db,
            """select u.email, s.user_id::text as user_id, s.plan, s.billing_interval, s.status, s.provider,
                      s.current_period_end, s.cancel_at_period_end, s.provider_subscription_id,
                      s.provider_customer_id, s.created_at, s.updated_at
                 from subscriptions s join users u on u.id = s.user_id order by s.updated_at desc limit 200""",
        ),
        lambda db: fetch_all(db, _LIVE_GROUPS_SQL),
        lambda db: fetch_all(
            db,
            f"""select e.provider, e.event_type, e.event_id, e.processed, e.error, e.received_at, u.email
                  from billing_events e left join users u on u.id::text = {_EVENT_USER}
                 where e.provider <> 'dodo_checkout'
                 order by e.received_at desc limit 40""",
        ),
        lambda db: fetch_one(
            db,
            """select count(*) filter (where status = 'canceled' and updated_at > now() - interval '30 days')::int
                        as canceled30,
                      count(*) filter (where created_at > now() - interval '30 days')::int as new30
                 from subscriptions""",
        ),
    )
    return {"subs": subs, "events": events, **revenue(groups), "churn": churn or {"canceled30": 0, "new30": 0}}


# ============================================================================
# AI apps (OAuth clients)
# ============================================================================


async def apps(db: AsyncSession) -> list[dict[str, Any]]:
    """MCP clients registered through OAuth, with users, live tokens and recent calls."""
    return await fetch_all(
        db,
        """select c.client_id, c.info->>'client_name' as client_name, c.info->'redirect_uris'->>0 as redirect,
                  c.created_at,
                  count(distinct t.user_id) filter (where t.revoked_at is null and t.refresh_expires_at > now())::int
                    as users,
                  count(t.id) filter (where t.revoked_at is null and t.access_expires_at > now())::int as active_tokens,
                  max(t.last_used_at) as last_used,
                  (select count(*) from tool_calls tc join oauth_tokens ot on ot.id = tc.oauth_token_id
                    where ot.client_id = c.client_id and tc.created_at > now() - interval '30 days')::int as calls30
             from oauth_clients c left join oauth_tokens t on t.client_id = c.client_id
            group by c.client_id order by max(t.last_used_at) desc nulls last, c.created_at desc
            limit 500""",
    )


# ============================================================================
# System
# ============================================================================


def _check(name: str, ok: bool, detail: str) -> dict[str, Any]:
    return {"name": name, "ok": ok, "detail": detail}


def _tools_check(label: str, enabled: bool, tools: list[dict[str, Any]] | None, port: int) -> dict[str, Any]:
    if not enabled:
        return _check(label, True, "Disabled")
    return _check(label, bool(tools), f"{len(tools)} tools on 127.0.0.1:{port}" if tools else "Not reachable")


async def system() -> dict[str, Any]:
    """Configuration checks, tool-service reachability, webhooks, database size/tables/migrations, audit log."""
    import asyncio

    s = get_settings()
    (meta, google), (db_info, tables, hooks, migrations, audit) = await asyncio.gather(
        asyncio.gather(
            tools_client.list_tools("meta"), tools_client.list_tools("google") if s.enable_google else _nothing()
        ),
        concurrent_reads(
            lambda db: fetch_one(
                db, "select pg_size_pretty(pg_database_size(current_database())) as size, now() as now"
            ),
            lambda db: fetch_all(
                db,
                """select relname as table, n_live_tup::int as rows from pg_stat_user_tables
                                         order by n_live_tup desc limit 12""",
            ),
            lambda db: fetch_one(
                db,
                """select max(received_at) as last, count(*) filter (where error is not null)::int
                                          as failed from billing_events where provider = 'dodo'""",
            ),
            lambda db: fetch_all(db, "select name, applied_at from schema_migrations order by name"),
            lambda db: fetch_all(
                db,
                """select admin_email, target_email, target_user_id::text as target_user_id, action, details,
                          created_at
                     from admin_actions order by created_at desc limit 100""",
            ),
        ),
    )
    failed = (hooks or {}).get("failed") or 0
    last = (hooks or {}).get("last")
    google_detail = (
        ("Configured" if s.google_configured else "Missing GOOGLE_CLIENT_ID or GOOGLE_CLIENT_SECRET")
        if s.enable_google
        else "Disabled (ENABLE_GOOGLE=false)"
    )
    checks = [
        _check(
            "Meta login (OAuth app)",
            s.meta_configured,
            "META_APP_ID set" if s.meta_configured else "Set META_APP_ID and META_APP_SECRET",
        ),
        _tools_check("Meta tools service", True, meta, s.meta_tools_port),
        _check("Google Ads login", not s.enable_google or s.google_configured, google_detail),
        _tools_check("Google Ads tools service", s.enable_google, google, s.google_tools_port),
        _check(
            "Billing (Dodo Payments)",
            plans.billing_ready(),
            f"Dodo {s.dodo_env}" + (" · one-time payments" if plans.dodo_one_time() else "")
            if plans.billing_ready()
            else "Set DODO_API_KEY, DODO_WEBHOOK_SECRET and DODO_ONE_TIME_PRODUCT_ID or the DODO_PRODUCT_* IDs",
        ),
        _check(
            "Webhooks received",
            failed == 0,
            f"{'last ' + last.strftime('%Y-%m-%d %H:%M') + ' UTC' if last else 'none yet'} · {failed} failed",
        ),
        _check("Public URL", s.base_url.startswith("https://"), s.base_url),
        _check("Environment", True, "production" if s.is_prod else "development"),
    ]
    return {
        "checks": checks,
        "db": db_info or {"size": "—", "now": _now()},
        "tables": tables,
        "migrations": migrations,
        "audit": audit,
    }


async def _nothing() -> None:
    return None
