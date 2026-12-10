"""What the dashboard shows about the platforms: the list (one tile each) and one platform's page (its
connection, accounts with the AI-access switch, the tools the AI gets, and questions to try)."""

from __future__ import annotations

import asyncio
import re
import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, NotFound
from app.db.models import Connection
from app.mcp import connectors_client
from app.services.connections import connection_payload
from app.services.platforms.registry import KIND_TITLES, SPECS, Spec, configured
from app.services.subscriptions import plan_for
from app.services.usage import (
    accounts_for,
    calls_this_month,
    calls_this_month_on,
    list_connections,
    save_enabled_accounts,
)


def summary(sp: Spec, conn: Connection | None, tools: int) -> dict[str, Any]:
    ok, why = configured(sp.key)
    return {
        "key": sp.key,
        "name": sp.name,
        "kind": sp.kind,
        "about": sp.about,
        "color": sp.color,
        "short": sp.short,
        "connect": sp.connect,
        "configured": ok,
        "not_configured_reason": why or None,
        "account_word": sp.account_word,
        "token_label": sp.token_label,
        "setup_hint": sp.setup_hint,
        "tools": tools,
        "connection": connection_payload(conn),
    }


async def platform_list(by_platform: dict[str, Connection]) -> list[dict[str, Any]]:
    """Every platform, in registry order (grouped by kind), with this user's connection when there is one."""
    lists = await asyncio.gather(*(connectors_client.list_tools(k) for k in SPECS))
    return [
        summary(sp, by_platform.get(key), len(tools or []))
        for (key, sp), tools in zip(SPECS.items(), lists, strict=True)
    ]


def _require(key: str) -> Spec:
    sp = SPECS.get(key)
    if sp is None:
        raise NotFound("Not found.")
    return sp


_FIRST_SENTENCE = re.compile(r"^(.+?[.!?])(\s|$)", re.S)


def _readable(name: str) -> str:
    """ "list_report_suites" → "List report suites"."""
    words = name.replace("_", " ").strip()
    return words[:1].upper() + words[1:]


def _tool(sp: Spec, t: dict[str, Any]) -> dict[str, Any]:
    """A tool as people see it: a readable title and one sentence. The full description (written for the AI,
    with argument details) stays available behind "Details"."""
    description = str(t.get("description") or "").removeprefix(f"[{sp.name}] ").strip()
    first = description.split("\n\n", 1)[0].replace("\n", " ")
    m = _FIRST_SENTENCE.match(first)
    summary = (m.group(1) if m else first).strip()
    if len(summary) > 160:
        summary = summary[:157].rsplit(" ", 1)[0] + "…"
    own = t["name"].removeprefix(f"{sp.key}_")
    return {
        "name": t["name"],
        "title": _readable(str(t.get("title") or "").removeprefix(f"{sp.name}: ") or own),
        "summary": summary,
        "description": description,
        "read_only": bool((t.get("annotations") or {}).get("readOnlyHint")),
    }


def examples(sp: Spec) -> list[str]:
    """Questions to try with this platform, in its own words."""
    campaign = sp.levels.get("campaign", "campaign").lower()
    account = sp.account_word
    by_kind = {
        "ads": [
            f"List my {sp.name} {account}s and what each spent last month.",
            f"Which {campaign}s in {sp.name} spent the most last week, and what did they return?",
            f"Compare {sp.name} spend, clicks and conversions this month with last month.",
        ],
        "analytics": [
            f"Which channels brought the most sessions and conversions in {sp.name} over the last 30 days?",
            f"Show the top landing pages in {sp.name} by conversions this month.",
        ],
        "attribution": [
            f"Installs and in-app events by media source in {sp.name} this week.",
            f"Which {campaign}s brought the most installs last month?",
        ],
        "verification": [
            f"Which placements had the most brand-safety or fraud issues in {sp.name} last week?",
            f"Viewability by campaign in {sp.name} this month.",
        ],
        "commerce": [
            f"What were my {sp.name} sales by day last week?",
            "Which products sold best this month?",
        ],
        "seo": [
            f"Top search queries and pages for my site in {sp.name} over the last 28 days.",
            "Which pages lost the most clicks compared with the previous period?",
        ],
    }
    return by_kind.get(sp.kind, [])


async def detail(db: AsyncSession, user_id: uuid.UUID, key: str) -> dict[str, Any]:
    """One platform's page."""
    sp = _require(key)
    conns = await list_connections(db, user_id)
    conn = next((c for c in conns if c.platform == key), None)
    plan, _ = await plan_for(db, user_id)
    rows = await accounts_for(db, user_id, plan, conns)
    tools = await connectors_client.list_tools(key)
    return {
        **summary(sp, conn, len(tools or [])),
        "kind_title": KIND_TITLES[sp.kind],
        "levels": sp.levels,
        "accounts": [r.as_dict() for r in rows if r.platform == key],
        "plan": {
            "id": plan.id,
            "name": plan.name,
            "accounts": plan.accounts,
            "enabled": sum(1 for r in rows if r.enabled),
            "calls": plan.calls,
            "calls_used": await calls_this_month(db, user_id),
        },
        "calls_this_month": await calls_this_month_on(db, user_id, key),
        "tools_available": tools is not None,
        "tool_list": [_tool(sp, t) for t in tools or []],
        "examples": examples(sp),
    }


async def save_accounts(db: AsyncSession, user_id: uuid.UUID, key: str, enabled: list[str]) -> dict[str, Any]:
    """Which of this platform's accounts the AI may use. Other platforms' choices stay as they are; the plan's
    account limit counts every platform together."""
    sp = _require(key)
    plan, _ = await plan_for(db, user_id)
    rows = await accounts_for(db, user_id, plan)
    mine = {r.id for r in rows if r.platform == key}
    wanted = [a for a in dict.fromkeys(enabled) if a in mine]
    others = [r.id for r in rows if r.platform != key and r.enabled]
    if len(others) + len(wanted) > plan.accounts:
        s = "" if plan.accounts == 1 else "s"
        raise AppError(
            f"The {plan.name} plan allows {plan.accounts} account{s} across all platforms, and {len(others)} "
            f"{'is' if len(others) == 1 else 'are'} already enabled elsewhere. Turn some off or upgrade.",
            status_code=422,
            code="over_limit",
        )
    await save_enabled_accounts(db, user_id, [*others, *wanted])
    n = len(wanted)
    return {**await detail(db, user_id, key), "message": f"Saved: {n} {sp.account_word}{'' if n == 1 else 's'} enabled"}
