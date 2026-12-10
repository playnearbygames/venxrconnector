"""Security middleware: response headers, CSRF check, request size limit, session loading."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import FastAPI, Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.responses import JSONResponse, Response

from app.core.config import get_settings
from app.core.errors import error_body
from app.core.ratelimit import RateLimitMiddleware

SESSION_COOKIE = "sid"
CSRF_HEADER = "x-requested-with"
CSRF_VALUE = "venxr"
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

# Paths that are called by other servers (no browser, no cookie), authenticated by their own signatures/tokens.
CSRF_EXEMPT_PREFIXES = ("/mcp", "/webhooks/", "/meta/data-deletion", "/register", "/token", "/revoke", "/authorize")

MAX_BODY_BYTES = {"/mcp": 50 * 1024 * 1024}  # base64 image/video uploads go through MCP tool arguments
DEFAULT_MAX_BODY = 1 * 1024 * 1024


def _csp() -> str:
    return "; ".join(
        [
            "default-src 'self'",
            "script-src 'self'",
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
            "font-src 'self' https://fonts.gstatic.com",
            "img-src 'self' data: https:",  # avatars from Google/GitHub/Facebook/LinkedIn
            "connect-src 'self'",
            "form-action 'self' https://*.dodopayments.com",
            "frame-ancestors 'none'",
            "base-uri 'self'",
            "object-src 'none'",
        ]
    )


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        response = await call_next(request)
        h = response.headers
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        h.setdefault("X-Frame-Options", "DENY")
        h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        h.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        if not request.url.path.startswith(("/mcp", "/.well-known")):
            h.setdefault("Content-Security-Policy", _csp())
        if get_settings().is_prod:
            h.setdefault("Strict-Transport-Security", "max-age=63072000; includeSubDomains; preload")
        if request.url.path.startswith("/api/"):
            h.setdefault("Cache-Control", "no-store")
        return response


class CsrfMiddleware(BaseHTTPMiddleware):
    """Browser state changes must carry `X-Requested-With: venxr` (a custom header cross-site forms can't send).
    Combined with SameSite=Lax cookies and same-origin CORS, this blocks cross-site request forgery."""

    async def dispatch(self, request: Request, call_next) -> Response:
        path = request.url.path
        if (
            request.method in UNSAFE_METHODS
            and path.startswith("/api/")
            and request.headers.get(CSRF_HEADER, "").lower() != CSRF_VALUE
        ):
            return JSONResponse(
                error_body("csrf", "Missing request header. Reload the page and try again."), status_code=403
            )
        return await call_next(request)


class BodySizeLimitMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        if request.method in UNSAFE_METHODS:
            limit = next((v for k, v in MAX_BODY_BYTES.items() if request.url.path.startswith(k)), DEFAULT_MAX_BODY)
            length = request.headers.get("content-length")
            if length and length.isdigit() and int(length) > limit:
                return JSONResponse(error_body("too_large", "Request body is too large."), status_code=413)
        return await call_next(request)


class SessionMiddleware(BaseHTTPMiddleware):
    """Loads the signed-in user (if any) into request.state.user once per request."""

    async def dispatch(self, request: Request, call_next) -> Response:
        request.state.user = None
        raw = request.cookies.get(SESSION_COOKIE)
        if raw and len(raw) < 200:
            from app.services.sessions import user_for_session  # local import: avoids a cycle at startup

            request.state.user = await user_for_session(raw)
        return await call_next(request)


def install_middleware(app: FastAPI) -> None:
    # Starlette runs the last-added middleware first: rate limit → size → CSRF → session → headers → gzip.
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(SessionMiddleware)
    app.add_middleware(CsrfMiddleware)
    app.add_middleware(BodySizeLimitMiddleware)
    app.add_middleware(RateLimitMiddleware)


def session_cookie_kwargs(max_age_seconds: int) -> dict:
    return {
        "key": SESSION_COOKIE,
        "httponly": True,
        "samesite": "lax",  # allows top-level OAuth redirects back, blocks cross-site POSTs
        "secure": get_settings().is_prod,
        "max_age": max_age_seconds,
        "path": "/",
    }


def utcnow() -> datetime:
    return datetime.now(UTC)
