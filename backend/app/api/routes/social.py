"""Social sign-in browser redirects: `/auth/{provider}/start` → provider → `/auth/{provider}/callback`.

The flow cookie (httpOnly, SameSite=Lax, 10 minutes, AES-GCM sealed) holds the state, the PKCE verifier, the
provider, the safe `next` path and the mode (login | link).
"""

from __future__ import annotations

import logging
from urllib.parse import urlencode

from fastapi import Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_user_optional, db_session, public_router, safe_next
from app.api.routes.auth import set_session_cookie
from app.core.config import get_settings
from app.core.middleware import SESSION_COOKIE
from app.core.security import safe_equal
from app.db.models import User
from app.services import auth as auth_service
from app.services import social

log = logging.getLogger("venxr.social")

router = public_router("/auth", policy="oauth", tags=["social"])

FLOW_COOKIE = "auth_flow"
FLOW_MAX_AGE = 10 * 60
ACCOUNT_PAGE = "/dashboard/account"


def with_query(path: str, key: str, value: str) -> str:
    return f"{path}{'&' if '?' in path else '?'}{urlencode({key: value})}"


def _redirect(path: str) -> RedirectResponse:
    """Same-site redirects only (every target goes through safe_next)."""
    return RedirectResponse(safe_next(path, "/"), status_code=303)


def _clear_flow(response: RedirectResponse) -> RedirectResponse:
    response.delete_cookie(FLOW_COOKIE, path="/", secure=get_settings().is_prod, httponly=True, samesite="lax")
    return response


@router.get("/{provider}/start")
async def start(provider: str, request: Request, next: str | None = None, mode: str | None = None) -> RedirectResponse:
    if not social.provider_enabled(provider):
        return _redirect(with_query("/login", "err", "That sign-in option isn’t available."))
    flow_mode: social.Mode = "link" if mode == "link" else "login"
    if flow_mode == "link" and current_user_optional(request) is None:
        return _redirect(with_query("/login", "next", ACCOUNT_PAGE))
    default = ACCOUNT_PAGE if flow_mode == "link" else "/dashboard"
    url, flow = social.begin_flow(provider, safe_next(next, default), flow_mode)  # type: ignore[arg-type]
    response = RedirectResponse(url, status_code=302)  # the provider's own sign-in page
    response.set_cookie(
        FLOW_COOKIE,
        flow.seal(),
        max_age=FLOW_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=get_settings().is_prod,
        path="/",
    )
    return response


@router.get("/{provider}/callback")
async def callback(
    provider: str,
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    error_description: str | None = None,
    db: AsyncSession = Depends(db_session),
) -> RedirectResponse:
    flow = social.FlowState.unseal(request.cookies.get(FLOW_COOKIE))
    fail_to = ACCOUNT_PAGE if flow and flow.mode == "link" else "/login"

    def fail(message: str) -> RedirectResponse:
        return _clear_flow(_redirect(with_query(fail_to, "err", message)))

    if (
        not social.is_provider(provider)
        or flow is None
        or flow.provider != provider
        or not state
        or len(state) > 200
        or not safe_equal(state, flow.state)
    ):
        return fail("That sign-in attempt expired or was opened in another browser. Try again.")
    name = social.label(provider)
    if error:
        return fail(
            "Sign-in was cancelled."
            if error == "access_denied"
            else f"{name} said: {(error_description or error)[:200]}"
        )
    if not code or len(code) > 2000:
        return fail("Sign-in failed. Try again.")
    try:
        profile = await social.finish_flow(flow, code)
        current: User | None = current_user_optional(request)
        user, created, linked = await social.resolve_social_user(db, flow.provider, profile, flow.mode, current)
    except social.SignInError as e:
        return fail(e.message)
    except Exception as e:  # noqa: BLE001 - provider trouble: generic message, details in the log only
        log.error("%s sign-in failed: %s", provider, type(e).__name__)
        return fail(f"{name} sign-in failed. Try again, or use email.")

    if flow.mode == "link":
        return _clear_flow(_redirect(with_query(ACCOUNT_PAGE, "msg", f"{name} sign-in connected.")))
    if user.suspended_at is not None:
        return fail(auth_service.suspended_message())
    raw = await auth_service.start_session(db, user.id, request.cookies.get(SESSION_COOKIE))
    message = (
        f"Welcome to {get_settings().company_name}!"
        if created
        else (f"{name} is now linked to your account." if linked else "")
    )
    target = safe_next(flow.next)
    response = _clear_flow(_redirect(with_query(target, "msg", message) if message else target))
    set_session_cookie(response, raw)
    return response
