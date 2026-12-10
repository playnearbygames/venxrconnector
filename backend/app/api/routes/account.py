"""Account settings API (`/api/v1/account`): profile, password, sign-in methods, sessions, account deletion."""

from __future__ import annotations

from typing import Literal

from fastapi import Depends, Request, Response
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import db_session, require_user, user_router
from app.api.routes.auth import clear_session_cookie
from app.core.errors import AppError, Conflict, NotFound, Unauthorized
from app.core.middleware import SESSION_COOKIE, utcnow
from app.core.ratelimit import limit
from app.core.security import verify_password
from app.db.models import Session, User
from app.schemas.account import AccountOut, IdentityOut, PasswordIn, ProviderOut, RevokedOut
from app.schemas.auth import UserOut
from app.services import auth as auth_service
from app.services import sessions, social
from app.services.subscriptions import active_subscription

router = user_router("/account", tags=["account"])

ProviderPath = Literal["google", "github", "microsoft", "facebook", "linkedin"]
# Subscriptions that keep charging until cancelled. Comps (manual) and one-time passes (dodo_once) just run out.
NON_RECURRING = ("manual", "dodo_once")


async def _fresh_user(db: AsyncSession, user: User) -> User:
    """The signed-in user loaded in this request's session (the session cache's copy is shared and read-only)."""
    fresh = await db.get(User, user.id)
    if fresh is None:
        raise Unauthorized("Log in to continue.")
    return fresh


@router.get("", response_model=AccountOut)
async def get_account(user: User = Depends(require_user), db: AsyncSession = Depends(db_session)) -> AccountOut:
    fresh = await _fresh_user(db, user)
    identities = await social.identities_for(db, user.id)
    count = (
        await db.execute(
            select(func.count()).select_from(Session).where(Session.user_id == user.id, Session.expires_at > utcnow())
        )
    ).scalar_one()
    return AccountOut(
        user=UserOut.of(fresh),
        identities=[
            IdentityOut(provider=i.provider, email=i.email, created_at=i.created_at, last_login_at=i.last_login_at)
            for i in identities
        ],
        providers=[ProviderOut(**p) for p in social.enabled_providers()],
        sessions=max(1, int(count)),
    )


@router.post("/password", status_code=204, dependencies=[Depends(limit("auth", per="user"))])
async def change_password(
    body: PasswordIn, request: Request, user: User = Depends(require_user), db: AsyncSession = Depends(db_session)
) -> Response:
    """Changes (or first sets) the password. Other browsers are signed out; this one stays signed in."""
    fresh = await _fresh_user(db, user)
    if fresh.password_hash and not verify_password(body.current or "", fresh.password_hash):
        raise AppError("Your current password is wrong.", code="wrong_password")
    await auth_service.set_password(db, fresh.id, body.password)
    await sessions.delete_user_sessions(db, fresh.id, keep_raw=request.cookies.get(SESSION_COOKIE))
    return Response(status_code=204)


@router.delete("/identities/{provider}", status_code=204)
async def unlink(
    provider: ProviderPath, user: User = Depends(require_user), db: AsyncSession = Depends(db_session)
) -> Response:
    fresh = await _fresh_user(db, user)
    try:
        await social.unlink_identity(db, fresh, provider)
    except social.SignInError as e:
        if e.code == "not_connected":
            raise NotFound(e.message, code=e.code) from e
        raise Conflict(e.message, code=e.code) from e
    return Response(status_code=204)


@router.post("/sessions/revoke-others", response_model=RevokedOut)
async def revoke_others(
    request: Request, user: User = Depends(require_user), db: AsyncSession = Depends(db_session)
) -> RevokedOut:
    revoked = await sessions.delete_user_sessions(db, user.id, keep_raw=request.cookies.get(SESSION_COOKIE) or "-")
    return RevokedOut(revoked=revoked)


@router.delete("", status_code=204)
async def delete_account(user: User = Depends(require_user), db: AsyncSession = Depends(db_session)) -> Response:
    """Deletes the user and everything that cascades from it. Refused while a paid subscription still renews."""
    sub = await active_subscription(db, user.id)
    if sub is not None and sub.provider not in NON_RECURRING and not sub.cancel_at_period_end:
        raise Conflict(
            "Cancel your subscription in “Manage billing” first, then delete your account.", code="subscription_active"
        )
    await db.execute(delete(User).where(User.id == user.id))
    sessions.forget_user(user.id)
    response = Response(status_code=204)
    clear_session_cookie(response)
    return response
