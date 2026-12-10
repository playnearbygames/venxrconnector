"""Email + password auth API: sign-up, log-in, log-out, password reset and email verification (`/api/v1/auth/*`)."""

from __future__ import annotations

import logging

from fastapi import BackgroundTasks, Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import db_session, public_router, require_user
from app.core.errors import Gone
from app.core.middleware import SESSION_COOKIE, session_cookie_kwargs
from app.core.ratelimit import limit
from app.db.models import User
from app.schemas.auth import ForgotIn, LoginIn, ResetIn, ResetPeekOut, SignupIn, UserOut, VerifyIn
from app.services import auth as auth_service
from app.services import sessions
from app.services.email import send_email

log = logging.getLogger("venxr.auth")

router = public_router("/auth", policy="public", tags=["auth"])

_attempts = limit("auth", per="ip", message="Too many attempts. Try again in 15 minutes.")
_emails = limit("email", per="ip", message="Too many emails requested. Try again in an hour.")


def set_session_cookie(response: Response, raw: str) -> None:
    response.set_cookie(value=raw, **session_cookie_kwargs(sessions.SESSION_MAX_AGE))


def clear_session_cookie(response: Response) -> None:
    kwargs = session_cookie_kwargs(0)
    response.delete_cookie(SESSION_COOKIE, path=kwargs["path"], secure=kwargs["secure"], httponly=True, samesite="lax")


async def _log_in(db: AsyncSession, request: Request, response: Response, user: User) -> UserOut:
    raw = await auth_service.start_session(db, user.id, request.cookies.get(SESSION_COOKIE))
    set_session_cookie(response, raw)
    return UserOut.of(user)


@router.get("/me", response_model=UserOut)
async def me(user: User = Depends(require_user)) -> UserOut:
    return UserOut.of(user)


@router.post("/signup", response_model=UserOut, dependencies=[Depends(_attempts)])
async def signup(
    body: SignupIn, request: Request, response: Response, db: AsyncSession = Depends(db_session)
) -> UserOut:
    user = await auth_service.signup(db, body.email, body.password)
    return await _log_in(db, request, response, user)


@router.post("/login", response_model=UserOut, dependencies=[Depends(_attempts)])
async def login(body: LoginIn, request: Request, response: Response, db: AsyncSession = Depends(db_session)) -> UserOut:
    user = await auth_service.login(db, body.email, body.password)
    return await _log_in(db, request, response, user)


@router.post("/logout", status_code=204)
async def logout(request: Request, db: AsyncSession = Depends(db_session)) -> Response:
    raw = request.cookies.get(SESSION_COOKIE)
    if raw and len(raw) < 200:
        await sessions.delete_session(db, raw)
    response = Response(status_code=204)
    clear_session_cookie(response)
    return response


@router.post("/forgot", status_code=204, dependencies=[Depends(_emails)])
async def forgot(body: ForgotIn, background: BackgroundTasks, db: AsyncSession = Depends(db_session)) -> Response:
    """Same answer whether or not the account exists; the email itself is sent after the response."""
    user = await auth_service.find_user_by_email(db, body.email)
    if user is not None and user.suspended_at is None:
        background.add_task(_send_quietly, *(await auth_service.prepare_reset_email(db, user)))
    return Response(status_code=204)


async def _send_quietly(to: str, subject: str, lines: list[str], button: tuple[str, str]) -> None:
    try:
        await send_email(to, subject, lines, button)
    except Exception as e:  # noqa: BLE001 - the response is already sent; log and move on
        log.error("reset email failed: %s", type(e).__name__)


@router.get("/reset/{token}", response_model=ResetPeekOut)
async def reset_peek(token: str, db: AsyncSession = Depends(db_session)) -> ResetPeekOut:
    found = await auth_service.peek_email_token(db, token, "reset") if len(token) <= 200 else None
    if found is None:
        raise Gone(
            "This link has expired. Reset links work once and expire after 1 hour. Request a new one.",
            code="link_expired",
        )
    return ResetPeekOut(email=found[1])


@router.post("/reset", response_model=UserOut, dependencies=[Depends(_attempts)])
async def reset(body: ResetIn, request: Request, response: Response, db: AsyncSession = Depends(db_session)) -> UserOut:
    user = await auth_service.reset_password(db, body.token, body.password)
    raw = await sessions.create_session(db, user.id)
    set_session_cookie(response, raw)
    return UserOut.of(user)


@router.post("/verify", status_code=204)
async def verify(body: VerifyIn, db: AsyncSession = Depends(db_session)) -> Response:
    await auth_service.verify_email(db, body.token)
    return Response(status_code=204)


@router.post("/verify/resend", status_code=204, dependencies=[Depends(_emails)])
async def verify_resend(user: User = Depends(require_user), db: AsyncSession = Depends(db_session)) -> Response:
    """Sends a new confirmation link (a no-op when the email is already confirmed)."""
    fresh = await db.get(User, user.id)
    if fresh is not None and fresh.email_verified_at is None:
        await auth_service.send_verification_email_safely(db, fresh)
    return Response(status_code=204)
