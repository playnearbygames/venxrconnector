"""Dashboard overview assembly, ad-account refresh and disconnect.

The overview runs its independent parts concurrently: the request session handles the private link,
connections and plan; usage statistics (one SQL round trip) and OAuth apps use their own sessions; the tool
list comes from the tool-service cache.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import fetch_one
from app.core.errors import AppError, NotFound
from app.core.security import decrypt
from app.db.models import Connection, User
from app.mcp import tools_client
from app.services import oauth_apps
from app.services.activity import concurrent_reads
from app.services.connections import connection_payload
from app.services.plans import Plan
from app.services.platforms import tokens, views
from app.services.platforms.registry import SPECS
from app.services.subscriptions import plan_for
from app.services.usage import BILLED_THIS_MONTH_SQL, accounts_for, list_connections

PLATFORM_LABEL = {"meta": "Meta", "google": "Google", **{k: v.name for k, v in SPECS.items()}}


def plan_summary(plan: Plan, sub: Any = None) -> dict[str, Any]:
    """The plan and, when there is one, its subscription's status (e.g. past_due: the last payment failed)."""
    return {
        "id": plan.id,
        "name": plan.name,
        "calls": plan.calls,
        "accounts": plan.accounts,
        "subscription_status": getattr(sub, "status", None),
    }


_USAGE_SQL = """
select
  (select count(*) from tool_calls where user_id = :uid)::int as total,
  (select count(*) from tool_calls where user_id = :uid and created_at > now() - interval '30 days')::int as last30,
  (select count(*) from tool_calls where user_id = :uid and status = 'error'
      and created_at > now() - interval '30 days')::int as errors30,
  (select count(*) from tool_calls where user_id = :uid and {billed})::int as this_month,
  coalesce((select json_agg(p order by p.calls desc) from (
      select coalesce(platform, 'unknown') as platform, count(*)::int as calls
        from tool_calls where user_id = :uid and {billed} group by 1) p), '[]') as by_platform,
  (select json_agg(json_build_object('day', to_char(d.day, 'YYYY-MM-DD'), 'calls', d.calls) order by d.day)
     from (select g.day, (select count(*) from tool_calls t where t.user_id = :uid and t.created_at >= g.day
                            and t.created_at < g.day + interval '1 day')::int as calls
             from generate_series(current_date - 13, current_date, interval '1 day') as g(day)) d) as daily,
  coalesce((select json_agg(r) from (
      select id::text as id, tool_name, status, duration_ms, error_message, client_user_agent, created_at
        from tool_calls where user_id = :uid order by created_at desc limit 8) r), '[]') as recent
""".replace("{billed}", BILLED_THIS_MONTH_SQL)


async def usage_summary(db: AsyncSession, user_id: uuid.UUID) -> dict[str, Any]:
    """Totals, this month's quota use, 14-day series and the 8 latest calls (one indexed round trip)."""
    row = await fetch_one(db, _USAGE_SQL, {"uid": user_id})
    assert row is not None
    return row


async def _own_part(db: AsyncSession, user_id: uuid.UUID) -> tuple[str, list[Connection], Plan, Any]:
    from app.services import mcp_links  # written by the auth/MCP work; imported lazily

    secret = await mcp_links.get_or_create_secret(db, user_id)
    conns = await list_connections(db, user_id)
    plan, sub = await plan_for(db, user_id)
    return secret, conns, plan, sub


async def overview(db: AsyncSession, user: User) -> dict[str, Any]:
    """Everything the dashboard overview shows."""
    from app.services import mcp_links

    s = get_settings()
    (secret, conns, plan, sub), (usage, apps), tools = await asyncio.gather(
        _own_part(db, user.id),
        concurrent_reads(lambda d: usage_summary(d, user.id), lambda d: oauth_apps.list_apps(d, user.id), limit=2),
        tools_client.tool_names(),
    )
    accounts = await accounts_for(db, user.id, plan, conns)
    by_platform = {c.platform: c for c in conns}
    return {
        "server_url": s.mcp_url,
        "private_link": mcp_links.private_link(secret),
        "connections": {
            "meta": connection_payload(by_platform.get("meta")),
            "google": connection_payload(by_platform.get("google")) if s.enable_google else None,
        },
        "platforms": await views.platform_list(by_platform),
        "plan": plan_summary(plan, sub),
        "usage": {**usage, "enabled_accounts": sum(1 for a in accounts if a.enabled)},
        "oauth_apps": apps,
        "tools": tools,
        "google_enabled": s.enable_google,
        "meta_configured": s.meta_configured,
        "google_configured": s.google_configured,
    }


def check_platform(platform: str, *, require_enabled: bool = True) -> str:
    """meta, google when it's enabled, or a platform in SPECS; 404 for anything else."""
    if platform == "meta" or platform in SPECS:
        return platform
    if platform == "google" and (get_settings().enable_google or not require_enabled):
        return platform
    raise NotFound("Not found.")


async def get_connection(db: AsyncSession, user_id: uuid.UUID, platform: str) -> Connection | None:
    return next((c for c in await list_connections(db, user_id) if c.platform == platform), None)


async def refresh_accounts(db: AsyncSession, user_id: uuid.UUID, platform: str) -> list[dict[str, Any]]:
    """Re-reads the ad accounts from the platform. A revoked token marks the connection for reconnecting."""
    from app.services import connections as conn_service

    conn = await get_connection(db, user_id, platform)
    if conn is None:
        raise NotFound(f"{PLATFORM_LABEL[platform]} Ads is not connected.")
    try:
        accounts = await _fetch_accounts(db, conn)
    except conn_service.ProviderError as err:
        message = str(getattr(err, "message", None) or err)
        if getattr(err, "reconnect", False):
            await conn_service.mark_needs_reconnect(db, conn.id, message)
            await db.commit()  # keep the status even though this request answers with an error
        raise AppError(message, status_code=502, code="provider_error") from err
    conn.metadata_ = {
        **(conn.metadata_ or {}),
        "ad_accounts": accounts,
        "accounts_synced_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
    }
    conn.updated_at = datetime.now(UTC)
    await db.flush()
    return accounts


async def _fetch_accounts(db: AsyncSession, conn: Connection) -> list[dict[str, Any]]:
    if conn.platform == "meta":
        from app.services import meta

        return await meta.list_ad_accounts(decrypt(conn.access_token_enc))
    if conn.platform in SPECS:
        token = await tokens.access_token(db, conn)
        return await tokens.list_accounts(conn.platform, token)
    from app.services import connections as conn_service
    from app.services import google

    return await google.list_accounts(await conn_service.google_access_token(db, conn))


async def disconnect(db: AsyncSession, user_id: uuid.UUID, platform: str) -> None:
    """Deletes the connection and its stored tokens."""
    await db.execute(delete(Connection).where(Connection.user_id == user_id, Connection.platform == platform))
