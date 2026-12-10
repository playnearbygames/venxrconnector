"""Call log API: the signed-in user's MCP tool calls, filtered and paginated, and one call's full trace."""

from __future__ import annotations

from typing import Any

from fastapi import Depends, Path, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import db_session, require_user, user_router
from app.core.errors import NotFound
from app.db.models import User
from app.schemas.dashboard import ActivityOut, CallDetail
from app.services import activity
from app.services.subscriptions import plan_for

router = user_router(tags=["activity"])

MAX_CALL_ID = 2**63 - 1


def call_filters(
    platform: str | None = Query(None, max_length=20),
    status: str | None = Query(None, max_length=20),
    tool: str | None = Query(None, max_length=200),
    q: str | None = Query(None, max_length=200),
    page: int = Query(1, ge=1, le=100_000),
) -> activity.CallFilters:
    """Shared by the user and admin call logs."""
    return activity.CallFilters.parse(platform, status, tool, q, page)


def parse_call_id(call_id: str) -> int:
    """Digits only (anything else is simply not found)."""
    if not call_id.isdigit() or int(call_id) > MAX_CALL_ID:
        raise NotFound("Call not found.")
    return int(call_id)


@router.get("/activity", response_model=ActivityOut)
async def list_activity(
    f: activity.CallFilters = Depends(call_filters),
    user: User = Depends(require_user),
    db: AsyncSession = Depends(db_session),
) -> dict[str, Any]:
    """The user's calls within their plan's log retention."""
    plan, _ = await plan_for(db, user.id)
    days = plan.log_retention_days
    return {**await activity.activity_for(user.id, f, days, days), "retention_days": days}


@router.get("/activity/{call_id}", response_model=CallDetail)
async def call_detail(
    call_id: str = Path(max_length=20), user: User = Depends(require_user), db: AsyncSession = Depends(db_session)
) -> dict[str, Any]:
    """One call's arguments, response and upstream API calls (404 for other users' calls)."""
    call = await activity.get_call(db, parse_call_id(call_id), user.id)
    if call is None:
        raise NotFound("Call not found.")
    return call
