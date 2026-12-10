"""MCP call log ("traces"): paginated list, call detail, summary stats and the tools a user has called.

`user_id=None` means every user (admin views). The WHERE clause is assembled only from the fixed fragments
below; filter values always travel as bound parameters.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import fetch_all, fetch_one, sessionmaker
from app.services.platforms.registry import LABELS as PLATFORMS  # every platform a call can belong to

PAGE_SIZE = 50

STATUSES = ("success", "error", "blocked")


async def concurrent_reads(*fns: Callable[[AsyncSession], Awaitable[Any]], limit: int = 4) -> list[Any]:
    """Runs independent read-only queries concurrently, each in its own short-lived session.
    `limit` caps how many pool connections one request may hold at once."""
    gate = asyncio.Semaphore(limit)

    async def run(fn: Callable[[AsyncSession], Awaitable[Any]]) -> Any:
        async with gate, sessionmaker()() as db:
            return await fn(db)

    return list(await asyncio.gather(*(run(fn) for fn in fns)))


@dataclass(frozen=True)
class CallFilters:
    platform: str | None = None
    status: str | None = None
    tool: str | None = None
    q: str | None = None
    page: int = 1

    @classmethod
    def parse(
        cls, platform: str | None, status: str | None, tool: str | None, q: str | None, page: int | None
    ) -> CallFilters:
        """Unknown values are ignored (like the old site): a bad filter shows everything rather than an error."""
        return cls(
            platform=platform if platform in PLATFORMS else None,
            status=status if status in STATUSES else None,
            tool=tool.strip()[:120] if tool and tool.strip() else None,
            q=q.strip()[:120] if q and q.strip() else None,
            page=max(1, page or 1),
        )


def _like(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _where(user_id: uuid.UUID | None, f: CallFilters, retention_days: int) -> tuple[str, dict[str, Any], bool]:
    """WHERE clause, params, and whether the users join is needed."""
    clauses = ["t.created_at > now() - make_interval(days => :days)"]
    params: dict[str, Any] = {"days": retention_days}
    if user_id is not None:
        clauses.append("t.user_id = :uid")
        params["uid"] = user_id
    if f.platform:
        clauses.append("t.platform = :platform")
        params["platform"] = f.platform
    if f.status:
        clauses.append("t.status = :status")
        params["status"] = f.status
    if f.tool:
        clauses.append("t.tool_name = :tool")
        params["tool"] = f.tool
    if f.q:
        clauses.append(
            "(t.tool_name ilike :q or t.error_message ilike :q or t.account_id ilike :q"
            + (" or u.email ilike :q)" if user_id is None else ")")
        )
        params["q"] = _like(f.q)
    return " and ".join(clauses), params, user_id is None


_ROW_COLUMNS = """t.id::text as id, {email} as user_email, t.tool_name, t.platform, t.status, t.duration_ms,
       t.error_message, t.account_id, t.auth_kind, t.oauth_client, t.client_user_agent,
       coalesce(jsonb_array_length(t.upstream_calls), 0)::int as upstream_count, t.created_at, t.billable"""


async def _page_rows(
    db: AsyncSession, where: str, params: dict[str, Any], join: bool, page: int
) -> list[dict[str, Any]]:
    columns = _ROW_COLUMNS.format(email="u.email" if join else "null::text")
    joined = "left join users u on u.id = t.user_id" if join else ""
    return await fetch_all(
        db,
        f"select {columns} from tool_calls t {joined} where {where} order by t.created_at desc limit :lim offset :off",
        {**params, "lim": PAGE_SIZE, "off": (page - 1) * PAGE_SIZE},
    )


async def _count(db: AsyncSession, where: str, params: dict[str, Any], join: bool) -> int:
    joined = "left join users u on u.id = t.user_id" if join and "u.email" in where else ""
    row = await fetch_one(db, f"select count(*)::int as n from tool_calls t {joined} where {where}", params)
    return row["n"] if row else 0


async def list_calls(user_id: uuid.UUID | None, f: CallFilters, retention_days: int) -> dict[str, Any]:
    """One page of the call log plus the total for pagination (both queries run concurrently)."""
    where, params, join = _where(user_id, f, retention_days)
    rows, total = await concurrent_reads(
        lambda db: _page_rows(db, where, params, join, f.page),
        lambda db: _count(db, where, params, join),
    )
    return {"rows": rows, "total": total, "page": f.page, "pages": max(1, -(-total // PAGE_SIZE))}


async def get_call(db: AsyncSession, call_id: int, user_id: uuid.UUID | None) -> dict[str, Any] | None:
    """Full trace of one call; `user_id` scopes it to its owner (None for admins)."""
    scope = "and t.user_id = :uid" if user_id is not None else ""
    params: dict[str, Any] = {"id": call_id}
    if user_id is not None:
        params["uid"] = user_id
    return await fetch_one(
        db,
        f"""select {_ROW_COLUMNS.format(email="u.email")}, t.arguments, t.response_body, t.upstream_calls,
                   t.response_bytes, t.request_id
              from tool_calls t left join users u on u.id = t.user_id
             where t.id = :id {scope}""",
        params,
    )


async def tool_names_used(db: AsyncSession, user_id: uuid.UUID | None) -> list[str]:
    """Distinct tool names in the log (for the tool filter)."""
    if user_id is None:
        rows = await fetch_all(db, "select distinct tool_name from tool_calls order by tool_name limit 1000")
    else:
        rows = await fetch_all(
            db,
            "select distinct tool_name from tool_calls where user_id = :uid order by tool_name limit 1000",
            {"uid": user_id},
        )
    return [r["tool_name"] for r in rows]


async def call_stats(db: AsyncSession, user_id: uuid.UUID | None, retention_days: int) -> dict[str, Any]:
    """Header numbers for the call log, in one round trip."""
    scope = "created_at > now() - make_interval(days => :days)" + (" and user_id = :uid" if user_id is not None else "")
    params: dict[str, Any] = {"days": retention_days}
    if user_id is not None:
        params["uid"] = user_id
    row = await fetch_one(
        db,
        f"""with scoped as (select platform, tool_name, status, duration_ms, created_at from tool_calls where {scope})
            select (select count(*) from scoped)::int as total,
                   (select count(*) from scoped where status = 'error')::int as errors,
                   (select count(*) from scoped where status = 'blocked')::int as blocked,
                   (select count(*) from scoped where created_at > now() - interval '24 hours')::int as last24,
                   (select percentile_cont(0.5) within group (order by duration_ms) from scoped)::int as p50,
                   (select percentile_cont(0.95) within group (order by duration_ms) from scoped)::int as p95,
                   coalesce((select json_agg(p order by p.calls desc) from (
                       select coalesce(platform, 'other') as platform, count(*)::int as calls
                         from scoped group by 1) p),
                     '[]') as by_platform,
                   coalesce((select json_agg(x order by x.calls desc) from (
                       select tool_name, count(*)::int as calls,
                              count(*) filter (where status = 'error')::int as errors, avg(duration_ms)::int as avg_ms
                         from scoped group by 1 order by 2 desc limit 10) x), '[]') as top_tools""",
        params,
    )
    assert row is not None
    return row


async def activity_for(
    user_id: uuid.UUID | None, f: CallFilters, retention_days: int, stats_days: int
) -> dict[str, Any]:
    """Everything the call-log page needs: page, stats, tool list (queries run concurrently)."""
    page, (stats, tools) = await asyncio.gather(
        list_calls(user_id, f, retention_days),
        concurrent_reads(
            lambda db: call_stats(db, user_id, stats_days),
            lambda db: tool_names_used(db, user_id),
            limit=2,
        ),
    )
    return {**page, "tools": tools, "stats": stats}
