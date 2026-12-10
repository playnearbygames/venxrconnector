"""Ad-platform connect flows (browser redirects):
`GET /connect/{meta|google}` → provider consent → `GET /oauth/{meta|google}/callback` → `/dashboard?msg=…`.
Google is available only when ENABLE_GOOGLE is on.

Every other platform (SPECS) that signs in on its own page: `GET /connect/{platform}` → consent →
`GET /oauth/callback` (one redirect URI for all of them) → `/dashboard?msg=…`. Platforms connected with a pasted
token or a store's app keys use the JSON API instead (`POST /api/v1/connections/{platform}/token`)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from urllib.parse import quote

from fastapi import Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_user_optional, db_session, public_router
from app.api.routes.social import with_query
from app.core.config import get_settings
from app.core.errors import NotFound
from app.core.security import random_token, safe_equal
from app.db.models import User
from app.services import connections, google, meta
from app.services.connections import ProviderError
from app.services.platforms import connect as platform_connect
from app.services.platforms import signin
from app.services.platforms.registry import FORM_PROVIDERS, SPECS, configured, spec

log = logging.getLogger("venxr.connect")

router = public_router(policy="oauth", tags=["connections"])

STATE_MAX_AGE = 10 * 60


def _state_cookie(platform: str) -> str:
    return f"oauth_state_{platform}"


def _dashboard(key: str, text: str) -> RedirectResponse:
    return RedirectResponse(with_query("/dashboard", key, text), status_code=303)


def _login_first(request: Request) -> RedirectResponse:
    return RedirectResponse(f"/login?next={quote(request.url.path, safe='/')}", status_code=303)


def _check_platform(platform: str) -> None:
    if platform == "meta" or (platform == "google" and get_settings().enable_google):
        return
    raise NotFound("Not found.")


def _configured(platform: str) -> bool:
    s = get_settings()
    return s.meta_configured if platform == "meta" else s.google_configured


@router.get("/connect/{platform}")
async def connect(platform: str, request: Request) -> RedirectResponse:
    if platform in SPECS:
        return await _connect_other(platform, request)
    _check_platform(platform)
    if current_user_optional(request) is None:
        return _login_first(request)
    if not _configured(platform):
        label = "Meta" if platform == "meta" else "Google Ads"
        return _dashboard("err", f"{label} is not configured on this server")
    state = random_token(24)
    url = meta.auth_url(state) if platform == "meta" else google.auth_url(state)
    response = RedirectResponse(url, status_code=302)  # the platform's own consent page
    response.set_cookie(
        _state_cookie(platform),
        state,
        max_age=STATE_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=get_settings().is_prod,
        path="/",
    )
    return response


@router.get("/oauth/{platform}/callback")
async def callback(
    platform: str,
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    error_description: str | None = None,
    db: AsyncSession = Depends(db_session),
) -> RedirectResponse:
    _check_platform(platform)
    user = current_user_optional(request)
    if user is None:
        return _login_first(request)
    expected = request.cookies.get(_state_cookie(platform))
    if error:
        response = _dashboard("err", f"Connection cancelled: {(error_description or error)[:200]}")
    elif (
        not expected or not state or len(state) > 200 or not safe_equal(expected, state) or not code or len(code) > 2000
    ):
        response = _dashboard("err", "OAuth state mismatch or missing code. Please try connecting again.")
    else:
        response = await (_finish_meta(db, user, code) if platform == "meta" else _finish_google(db, user, code))
    response.delete_cookie(
        _state_cookie(platform), path="/", secure=get_settings().is_prod, httponly=True, samesite="lax"
    )
    return response


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


async def _finish_meta(db: AsyncSession, user: User, code: str) -> RedirectResponse:
    try:
        token, expires_at, scopes = await meta.exchange_code(code)
        me = await meta.get_me(token)
        try:
            accounts = await meta.list_ad_accounts(token)
        except ProviderError as e:  # non-fatal: the tools fetch accounts live anyway
            log.warning("meta account listing failed: %s", e.message[:200])
            accounts = []
        await connections.upsert_connection(
            db,
            user_id=user.id,
            platform="meta",
            external_account_id=me["id"] or None,
            external_account_name=me["name"] or None,
            access_token=token,
            expires_at=expires_at,
            scopes=",".join(scopes),
            metadata={"ad_accounts": accounts, "accounts_synced_at": _now_iso()},
        )
    except ProviderError as e:
        return _dashboard("err", f"Could not connect Meta: {e.message[:300]}")
    except Exception as e:  # noqa: BLE001 - unexpected failure: generic message, type in the log
        log.error("meta connect failed: %s", type(e).__name__)
        return _dashboard("err", "Could not connect Meta. Try again.")
    if accounts:
        return _dashboard("msg", f"Meta Ads connected: {_plural(len(accounts), 'ad account')} found")
    return _dashboard(
        "msg", "Meta Ads connected, but no ad accounts were shared. Reconnect and select your ad accounts."
    )


async def _finish_google(db: AsyncSession, user: User, code: str) -> RedirectResponse:
    try:
        t = await google.exchange_code(code)
        if "adwords" not in t.scopes:
            return _dashboard("err", "Google Ads access was not granted. Please tick the Google Ads permission.")
        try:
            accounts = await google.list_accounts(t.access_token)
        except ProviderError as e:
            log.warning("google account listing failed: %s", e.message[:200])
            accounts = []
        await connections.upsert_connection(
            db,
            user_id=user.id,
            platform="google",
            external_account_id=t.sub,
            external_account_name=t.email,
            access_token=t.access_token,
            refresh_token=t.refresh_token,
            expires_at=t.expires_at,
            scopes=t.scopes,
            metadata={"ad_accounts": accounts, "accounts_synced_at": _now_iso()},
        )
    except ProviderError as e:
        return _dashboard("err", f"Could not connect Google: {e.message[:300]}")
    except Exception as e:  # noqa: BLE001
        log.error("google connect failed: %s", type(e).__name__)
        return _dashboard("err", "Could not connect Google. Try again.")
    if accounts:
        return _dashboard("msg", f"Google Ads connected: {_plural(len(accounts), 'account')} found")
    return _dashboard("msg", "Google Ads connected, but no Google Ads accounts were found for this Google login.")


# ----------------------------------------------------------------------------- the other platforms


def _with_state_cookie(response: RedirectResponse, cookie: str) -> RedirectResponse:
    response.set_cookie(
        platform_connect.STATE_COOKIE,
        cookie,
        max_age=platform_connect.STATE_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=get_settings().is_prod,
        path="/",
    )
    return response


async def _connect_other(platform: str, request: Request) -> RedirectResponse:
    if current_user_optional(request) is None:
        return _login_first(request)
    sp = spec(platform)
    if sp.provider in FORM_PROVIDERS:
        return _dashboard("err", f"{sp.name} connects with the form on the dashboard.")
    ok, why = configured(platform)
    if not ok:
        return _dashboard("err", why)
    try:
        if sp.provider == "x":  # OAuth 1.0a: a request token first, kept (encrypted) for the callback
            url, req_tok, req_sec = await signin.x_request_token()
            _, _, cookie = platform_connect.new_state(platform, rt=req_tok, rs=req_sec)
        else:
            state, verifier, cookie = platform_connect.new_state(platform)
            url = signin.consent_url(platform, state, verifier)
    except ProviderError as e:
        return _dashboard("err", f"Could not connect {sp.name}: {e.message[:300]}")
    return _with_state_cookie(RedirectResponse(url, status_code=302), cookie)


@router.get("/oauth/callback")
async def other_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    error_description: str | None = None,
    oauth_token: str | None = None,
    oauth_verifier: str | None = None,
    denied: str | None = None,
    db: AsyncSession = Depends(db_session),
) -> RedirectResponse:
    """Where every platform in SPECS sends the person back after its consent page."""
    user = current_user_optional(request)
    if user is None:
        return _login_first(request)
    saved = platform_connect.read_state(request.cookies.get(platform_connect.STATE_COOKIE))
    if saved is None:
        response = _dashboard("err", "The sign-in took too long or was started elsewhere. Please connect again.")
    else:
        response = await _finish_other(
            db, user, saved, code, state, error or denied, error_description, oauth_token, oauth_verifier
        )
    response.delete_cookie(
        platform_connect.STATE_COOKIE, path="/", secure=get_settings().is_prod, httponly=True, samesite="lax"
    )
    return response


async def _finish_other(
    db: AsyncSession,
    user: User,
    saved: dict,
    code: str | None,
    state: str | None,
    error: str | None,
    error_description: str | None,
    oauth_token: str | None,
    oauth_verifier: str | None,
) -> RedirectResponse:
    platform = saved["p"]
    sp = spec(platform)
    if error:
        return _dashboard("err", f"Connection cancelled: {(error_description or error)[:200]}")
    try:
        if sp.provider == "x":
            if not oauth_token or not oauth_verifier or not safe_equal(saved.get("rt", ""), oauth_token):
                return _dashboard("err", "X sign-in didn't match. Please connect again.")
            tok = await signin.x_access_token(oauth_token, saved.get("rs", ""), oauth_verifier[:200])
        else:
            if not state or not code or len(code) > 4000 or not safe_equal(saved.get("s", ""), state):
                return _dashboard("err", "OAuth state mismatch or missing code. Please try connecting again.")
            tok = await signin.exchange(platform, code, saved.get("v", ""))
        message = await platform_connect.save(db, user.id, platform, tok)
    except ProviderError as e:
        return _dashboard("err", f"Could not connect {sp.name}: {e.message[:300]}")
    except Exception as e:  # noqa: BLE001 - unexpected failure: generic message, type in the log
        log.error("%s connect failed: %s", platform, type(e).__name__)
        return _dashboard("err", f"Could not connect {sp.name}. Try again.")
    return _dashboard("msg", message)
