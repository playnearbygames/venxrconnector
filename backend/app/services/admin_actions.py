"""Everything an admin can change about a user.

Each action runs with its audit row (admin_actions: who, whom, what, details) in one transaction, so the audit
log can't miss a change. Rules: an admin can't suspend/sign out/demote/delete themselves; roles and deletion
are super-admin only; super admins (ADMIN_EMAILS) are protected from destructive actions.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import is_super_admin
from app.core.database import execute, fetch_one
from app.core.errors import AppError, NotFound
from app.db.models import User
from app.services import sessions
from app.services.plans import PAID_PLANS, PLANS
from app.services.platforms.registry import LABELS

ACTION_LABEL = {
    "comp_plan": "Granted a free plan",
    "remove_comp": "Removed the free plan",
    "suspend": "Suspended the account",
    "unsuspend": "Lifted the suspension",
    "sign_out": "Signed out of all devices",
    "revoke_ai_access": "Revoked all AI access",
    "revoke_app": "Revoked an AI app",
    "disconnect_platform": "Disconnected a platform",
    "make_admin": "Made admin",
    "remove_admin": "Removed admin",
    "delete_user": "Deleted the account",
}
NOT_ON_SELF = {"suspend", "remove_admin", "delete_user", "revoke_ai_access", "sign_out"}
SUPER_ONLY = {"make_admin", "remove_admin", "delete_user"}
PROTECTS_SUPER = {
    "suspend",
    "remove_admin",
    "delete_user",
    "revoke_ai_access",
    "sign_out",
    "disconnect_platform",
    "revoke_app",
}
# Actions after which the target's cached sessions must drop at once.
FORGET_AFTER = {"suspend", "sign_out", "make_admin", "remove_admin", "delete_user"}


class ActionError(AppError):
    """The admin asked for something that isn't allowed or doesn't apply; shown to them as-is."""

    status_code, code = 400, "action_failed"


@dataclass
class ActionInput:
    plan: str | None = None
    months: str | None = None
    reason: str | None = None
    client_id: str | None = None
    platform: str | None = None
    confirm: str | None = None


@dataclass
class Target:
    id: uuid.UUID
    email: str
    is_admin: bool
    suspended_at: datetime | None


@dataclass
class Outcome:
    message: str
    details: dict[str, Any] = field(default_factory=dict)


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def check_allowed(admin: User, target: Target, action: str) -> None:
    """Permission rules, checked before anything changes."""
    is_self = target.id == admin.id
    if is_self and action in NOT_ON_SELF:
        raise ActionError("You can't do that to your own account from the admin panel.")
    if action in SUPER_ONLY and not is_super_admin(admin):
        raise ActionError("Only a super admin (listed in ADMIN_EMAILS) can do that.")
    if not is_self and action in PROTECTS_SUPER and is_super_admin(target):  # type: ignore[arg-type]
        raise ActionError("That user is a super admin. Remove them from ADMIN_EMAILS first.")


# ---------------- Individual actions ----------------

_END_COMP = """update subscriptions set status = 'canceled', updated_at = now()
                where user_id = :uid and provider = 'manual' and status <> 'canceled'"""


async def _comp_plan(db: AsyncSession, admin: User, t: Target, i: ActionInput) -> Outcome:
    if i.plan not in PAID_PLANS:
        raise ActionError("Pick Starter, Pro or Agency.")
    months: int | None = None
    if i.months != "forever":
        months = int(i.months) if i.months and i.months.isdigit() else 0
        if months not in (1, 3, 6, 12):
            raise ActionError("Pick how long the free plan lasts.")
    reason = (i.reason or "").strip()[:200]
    await execute(db, _END_COMP, {"uid": t.id})  # one comp plan at a time
    await execute(
        db,
        """insert into subscriptions(user_id, provider, provider_subscription_id, plan, billing_interval, status,
                                     current_period_start, current_period_end, raw)
           values (:uid, 'manual', :sid, :plan, 'month', 'active', now(), :end, cast(:raw as jsonb))""",
        {
            "uid": t.id,
            "sid": f"manual_{uuid.uuid4()}",
            "plan": i.plan,
            "end": datetime.now(UTC) + timedelta(days=30 * months) if months else None,
            "raw": json.dumps({"granted_by": admin.email, "reason": reason}),
        },
    )
    span = f" for {_plural(months, 'month')}" if months else ""
    return Outcome(
        f"{t.email} now has {PLANS[i.plan].name} for free{span}.",  # type: ignore[index]
        {"plan": i.plan, "months": months or "forever", "reason": reason},
    )


async def _remove_comp(db: AsyncSession, admin: User, t: Target, i: ActionInput) -> Outcome:
    if not await execute(db, _END_COMP, {"uid": t.id}):
        raise ActionError("This user has no free plan to remove.")
    return Outcome(f"Free plan removed from {t.email}.")


async def _suspend(db: AsyncSession, admin: User, t: Target, i: ActionInput) -> Outcome:
    reason = (i.reason or "").strip()[:300]
    if not reason:
        raise ActionError("Add a reason for the suspension. It is kept in the audit log.")
    await execute(
        db, "update users set suspended_at = now(), suspended_reason = :r where id = :uid", {"uid": t.id, "r": reason}
    )
    await execute(db, "delete from sessions where user_id = :uid", {"uid": t.id})
    return Outcome(
        f"{t.email} is suspended. Their sessions, private link and AI apps stop working immediately.",
        {"reason": reason},
    )


async def _unsuspend(db: AsyncSession, admin: User, t: Target, i: ActionInput) -> Outcome:
    if t.suspended_at is None:
        raise ActionError("This account is not suspended.")
    await execute(db, "update users set suspended_at = null, suspended_reason = null where id = :uid", {"uid": t.id})
    from app.core.config import get_settings

    return Outcome(f"{t.email} can use {get_settings().company_name} again.")


async def _sign_out(db: AsyncSession, admin: User, t: Target, i: ActionInput) -> Outcome:
    n = await execute(db, "delete from sessions where user_id = :uid", {"uid": t.id})
    return Outcome(f"Signed {t.email} out of {_plural(n, 'session')}.", {"sessions": n})


async def _revoke_ai_access(db: AsyncSession, admin: User, t: Target, i: ActionInput) -> Outcome:
    a = await execute(
        db, "update oauth_tokens set revoked_at = now() where user_id = :uid and revoked_at is null", {"uid": t.id}
    )
    links = await execute(
        db, "update mcp_tokens set revoked_at = now() where user_id = :uid and revoked_at is null", {"uid": t.id}
    )
    return Outcome(
        f"Revoked {_plural(a, 'OAuth token')} and {_plural(links, 'private link')}. "
        f"{t.email} must reconnect their AI apps.",
        {"oauth_tokens": a, "private_links": links},
    )


async def _revoke_app(db: AsyncSession, admin: User, t: Target, i: ActionInput) -> Outcome:
    client_id = (i.client_id or "").strip()
    if not client_id:
        raise ActionError("Pick the app to revoke.")
    n = await execute(
        db,
        "update oauth_tokens set revoked_at = now() where user_id = :uid and client_id = :cid and revoked_at is null",
        {"uid": t.id, "cid": client_id},
    )
    row = await fetch_one(
        db, "select info->>'client_name' as n from oauth_clients where client_id = :cid", {"cid": client_id}
    )
    name = row["n"] if row else None
    return Outcome(
        f"Revoked {name or 'that app'} for {t.email}.", {"client_id": client_id, "client_name": name, "tokens": n}
    )


async def _disconnect_platform(db: AsyncSession, admin: User, t: Target, i: ActionInput) -> Outcome:
    if i.platform not in LABELS:
        raise ActionError("Unknown platform.")
    if not await execute(
        db, "delete from connections where user_id = :uid and platform = :p", {"uid": t.id, "p": i.platform}
    ):
        raise ActionError("That platform is not connected.")
    label = LABELS[i.platform]
    return Outcome(f"Disconnected {label} for {t.email}. Stored tokens were deleted.", {"platform": i.platform})


async def _set_admin(db: AsyncSession, t: Target, value: bool) -> Outcome:
    await execute(db, "update users set is_admin = :v where id = :uid", {"uid": t.id, "v": value})
    if value:
        return Outcome(f"{t.email} is now an admin.")
    return Outcome(f"{t.email} is no longer an admin (unless listed in ADMIN_EMAILS).")


async def _make_admin(db: AsyncSession, admin: User, t: Target, i: ActionInput) -> Outcome:
    return await _set_admin(db, t, True)


async def _remove_admin(db: AsyncSession, admin: User, t: Target, i: ActionInput) -> Outcome:
    return await _set_admin(db, t, False)


async def _delete_user(db: AsyncSession, admin: User, t: Target, i: ActionInput) -> Outcome:
    if (i.confirm or "").strip().lower() != t.email.lower():
        raise ActionError("Type the user’s email exactly to confirm the deletion.")
    paid = await fetch_one(
        db,
        """select 1 as x from subscriptions
            where user_id = :uid and provider in ('dodo', 'paddle', 'revenuecat')
              and status in ('active', 'trialing', 'past_due') and not cancel_at_period_end limit 1""",
        {"uid": t.id},
    )
    if paid:
        raise ActionError(
            "This user has an active paid subscription. Cancel it in Dodo first, then delete the account."
        )
    return Outcome(f"Deleted {t.email} and all their data.", {"email": t.email})


Handler = Callable[[AsyncSession, User, Target, ActionInput], Awaitable[Outcome]]
HANDLERS: dict[str, Handler] = {
    "comp_plan": _comp_plan,
    "remove_comp": _remove_comp,
    "suspend": _suspend,
    "unsuspend": _unsuspend,
    "sign_out": _sign_out,
    "revoke_ai_access": _revoke_ai_access,
    "revoke_app": _revoke_app,
    "disconnect_platform": _disconnect_platform,
    "make_admin": _make_admin,
    "remove_admin": _remove_admin,
    "delete_user": _delete_user,
}


# ---------------- Entry point ----------------


async def run_action(db: AsyncSession, admin: User, target_id: uuid.UUID, action: str, data: ActionInput) -> str:
    """Runs one admin action and its audit row in a single transaction. Returns a message for the admin.
    Any error rolls the whole thing back (the request session is discarded)."""
    handler = HANDLERS.get(action)
    if handler is None:
        raise ActionError("Unknown action.")
    row = await fetch_one(
        db, "select id, email, is_admin, suspended_at from users where id = :id for update", {"id": target_id}
    )
    if row is None:
        raise NotFound("User not found.")
    target = Target(**row)
    check_allowed(admin, target, action)
    outcome = await handler(db, admin, target, data)
    await execute(
        db,
        """insert into admin_actions(admin_user_id, admin_email, target_user_id, target_email, action, details)
           values (:aid, :aemail, :tid, :temail, :action, cast(:details as jsonb))""",
        {
            "aid": admin.id,
            "aemail": admin.email,
            "tid": target.id,
            "temail": target.email,
            "action": action,
            "details": json.dumps(outcome.details),
        },
    )
    if action == "delete_user":  # after the audit row (target_user_id is set null by the FK)
        await execute(db, "delete from users where id = :uid", {"uid": target.id})
    await db.commit()
    if action in FORGET_AFTER:
        sessions.forget_user(target.id)
    return outcome.message
