"""Admin API (404 for everyone who isn't an admin): analytics, users, connections, calls, billing, apps, system,
and the audited user actions."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import Depends, Path, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import admin_router, db_session, is_super_admin, require_admin
from app.api.routes.activity import call_filters, parse_call_id
from app.core.errors import NotFound
from app.core.ratelimit import limit
from app.db.models import User
from app.schemas.admin import (
    ActionIn,
    AppRow,
    BillingAdminOut,
    ConnectionsOut,
    MessageOut,
    OverviewOut,
    SystemOut,
    UsageOut,
    UserDetailOut,
    UsersOut,
)
from app.schemas.dashboard import ActivityOut, CallDetail
from app.services import activity, admin_actions
from app.services import admin as service

router = admin_router("/admin", tags=["admin"])

ADMIN_CALL_RETENTION = 400  # days of calls the admin log shows
ADMIN_STATS_DAYS = 30


def _user_id(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError:
        raise NotFound("User not found.") from None


def _opt(value: str | None) -> str | None:
    return value.strip()[:120] if value and value.strip() else None


@router.get("/overview", response_model=OverviewOut)
async def overview() -> dict[str, Any]:
    """KPIs, revenue, 30-day series, top users/tools/clients, recent errors, users near their limit."""
    return await service.overview()


@router.get("/users", response_model=UsersOut)
async def users(
    q: str | None = Query(None, max_length=200),
    plan: str | None = Query(None, max_length=20),
    platform: str | None = Query(None, max_length=20),
    state: str | None = Query(None, max_length=20),
    sort: str | None = Query(None, max_length=20),
    db: AsyncSession = Depends(db_session),
) -> dict[str, Any]:
    """Users with plan, connections and usage. state: active|inactive|near|reconnect|suspended|comp;
    platform: meta|google|none; sort: calls|total|last (default newest first)."""
    f = {"q": _opt(q), "plan": _opt(plan), "platform": _opt(platform), "state": _opt(state), "sort": _opt(sort)}
    return await service.users(db, f)


@router.get("/users/{user_id}", response_model=UserDetailOut)
async def user_detail(
    user_id: str = Path(max_length=40), admin: User = Depends(require_admin), db: AsyncSession = Depends(db_session)
) -> dict[str, Any]:
    """Everything about one user, plus the audit log of admin actions on them."""
    detail = await service.user_detail(db, _user_id(user_id))
    if detail is None:
        raise NotFound("User not found.")
    return {**detail, "viewer_is_super": is_super_admin(admin)}


@router.post(
    "/users/{user_id}/actions", response_model=MessageOut, dependencies=[Depends(limit("admin_action", per="user"))]
)
async def user_action(
    body: ActionIn,
    user_id: str = Path(max_length=40),
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(db_session),
) -> dict[str, str]:
    """Runs one audited action on a user (permissions checked in the service)."""
    data = admin_actions.ActionInput(
        plan=body.plan,
        months=body.months,
        reason=body.reason,
        client_id=body.client_id,
        platform=body.platform,
        confirm=body.confirm,
    )
    return {"message": await admin_actions.run_action(db, admin, _user_id(user_id), body.action, data)}


@router.get("/connections", response_model=ConnectionsOut)
async def connections(
    platform: str | None = Query(None, max_length=20),
    status: str | None = Query(None, max_length=30),
    db: AsyncSession = Depends(db_session),
) -> dict[str, Any]:
    """Every platform connection; status may be active|needs_reconnect|expiring."""
    return await service.connections(db, _opt(platform), _opt(status))


@router.get("/usage", response_model=UsageOut)
async def usage(days: int = Query(30)) -> dict[str, Any]:
    """Tool calls by tool, platform, client, hour and status over 7, 30 or 90 days."""
    return await service.usage(days if days in (7, 30, 90) else 30)


@router.get("/calls", response_model=ActivityOut)
async def calls(f: activity.CallFilters = Depends(call_filters)) -> dict[str, Any]:
    """Every user's calls (same filters as the activity log)."""
    data = await activity.activity_for(None, f, ADMIN_CALL_RETENTION, ADMIN_STATS_DAYS)
    return {**data, "retention_days": ADMIN_CALL_RETENTION}


@router.get("/calls/{call_id}", response_model=CallDetail)
async def call_detail(call_id: str = Path(max_length=20), db: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    """Any call's full trace."""
    call = await activity.get_call(db, parse_call_id(call_id), None)
    if call is None:
        raise NotFound("Call not found.")
    return call


@router.get("/billing", response_model=BillingAdminOut)
async def billing() -> dict[str, Any]:
    """Subscriptions, MRR, webhooks and churn."""
    return await service.billing()


@router.get("/apps", response_model=list[AppRow])
async def apps(db: AsyncSession = Depends(db_session)) -> list[dict[str, Any]]:
    """MCP clients that registered through OAuth."""
    return await service.apps(db)


@router.get("/system", response_model=SystemOut)
async def system() -> dict[str, Any]:
    """Configuration checks, tool services, webhooks, database and the admin audit log."""
    return await service.system()
