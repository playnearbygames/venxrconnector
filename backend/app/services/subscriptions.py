"""Which plan a user is on right now."""

from __future__ import annotations

import uuid

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.middleware import utcnow
from app.db.models import Subscription
from app.services.plans import Plan, plan

LIVE_STATUSES = ("active", "trialing", "past_due")


async def active_subscription(db: AsyncSession, user_id: uuid.UUID) -> Subscription | None:
    """Newest subscription that grants access. Free (comp) and one-time plans stop at their end date."""
    now = utcnow()
    return (
        await db.execute(
            select(Subscription)
            .where(
                Subscription.user_id == user_id,
                Subscription.status.in_(LIVE_STATUSES),
                or_(
                    Subscription.provider.notin_(("manual", "dodo_once")),
                    Subscription.current_period_end.is_(None),
                    Subscription.current_period_end > now,
                ),
            )
            .order_by(Subscription.updated_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def latest_subscription(db: AsyncSession, user_id: uuid.UUID) -> Subscription | None:
    return (
        await db.execute(
            select(Subscription)
            .where(Subscription.user_id == user_id)
            .order_by(Subscription.updated_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def plan_for(db: AsyncSession, user_id: uuid.UUID) -> tuple[Plan, Subscription | None]:
    sub = await active_subscription(db, user_id)
    return plan(sub.plan if sub else None), sub
