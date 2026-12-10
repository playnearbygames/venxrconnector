"""Billing API (Dodo Payments): plan and usage, hosted checkout, customer portal, plan change, sync."""

from __future__ import annotations

from typing import Any

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import db_session, require_user, user_router
from app.core.ratelimit import limit
from app.db.models import User
from app.schemas.billing import BillingOut, ChangeOut, PlanChoice, SyncOut, UrlOut
from app.services import billing_dodo

router = user_router(tags=["billing"])
_billing_limit = [Depends(limit("billing", per="user"))]


@router.get("/billing", response_model=BillingOut)
async def billing(user: User = Depends(require_user), db: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    """Current plan, latest subscription (or the one that ended) and this month's usage."""
    return await billing_dodo.billing_overview(db, user)


@router.post("/billing/checkout", response_model=UrlOut, dependencies=_billing_limit)
async def checkout(
    body: PlanChoice, user: User = Depends(require_user), db: AsyncSession = Depends(db_session)
) -> dict:
    """Starts a hosted Dodo checkout for a paid plan."""
    return {"url": await billing_dodo.start_checkout(db, user, body.plan, body.interval)}


@router.post("/billing/portal", response_model=UrlOut, dependencies=_billing_limit)
async def portal(user: User = Depends(require_user), db: AsyncSession = Depends(db_session)) -> dict:
    """A link to Dodo's customer portal (card, invoices, cancel)."""
    return {"url": await billing_dodo.open_portal(db, user)}


@router.post("/billing/change", response_model=ChangeOut, dependencies=_billing_limit)
async def change(body: PlanChoice, user: User = Depends(require_user), db: AsyncSession = Depends(db_session)) -> dict:
    """Switches plan in place (subscriptions) or returns a checkout URL (one-time, comp, no plan)."""
    return await billing_dodo.change(db, user, body.plan, body.interval)


@router.post("/billing/sync", response_model=SyncOut, dependencies=_billing_limit)
async def sync(user: User = Depends(require_user), db: AsyncSession = Depends(db_session)) -> dict:
    """Refreshes the subscription after returning from checkout."""
    return await billing_dodo.sync(db, user)
