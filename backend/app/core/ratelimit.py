"""Rate limiting for every endpoint.

Fixed-window counters keyed by (policy, subject), where the subject is the signed-in user or, for anonymous
requests, the client IP. Limits are declared per route with `Depends(limit("auth"))`; `RateLimitMiddleware`
also applies a global per-IP ceiling to every request, so nothing is unlimited.

The store is in-process (one instance). For several instances behind a load balancer, swap `MemoryStore`
for a shared store (e.g. Redis INCR + EXPIRE) with the same `hit()` signature.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from math import ceil

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, Response

from app.core.errors import error_body


@dataclass(frozen=True)
class Policy:
    limit: int
    window_seconds: int


# Per-route policies. Keep these conservative; the frontend never needs more than a few calls per page.
POLICIES: dict[str, Policy] = {
    "global": Policy(600, 60),  # every request, per IP
    "public": Policy(120, 60),  # public JSON endpoints, per IP
    "api": Policy(240, 60),  # signed-in API, per user
    "auth": Policy(20, 15 * 60),  # log in / sign up / reset submit, per IP
    "email": Policy(6, 60 * 60),  # anything that sends an email, per IP
    "oauth": Policy(30, 60),  # social / platform OAuth redirects, per IP
    "mcp": Policy(120, 60),  # MCP requests, per credential
    "oauth_server": Policy(60, 60),  # /register /token /authorize, per IP
    "admin": Policy(300, 60),  # admin API, per admin
    "admin_action": Policy(30, 60),  # admin write actions, per admin
    "webhook": Policy(300, 60),  # payment and Meta callbacks, per IP
    "billing": Policy(20, 60),  # checkout / portal / change, per user
}


class MemoryStore:
    """Fixed-window counters. O(1) per hit; expired windows are swept lazily."""

    def __init__(self) -> None:
        self._counts: dict[tuple[str, str, int], int] = {}
        self._last_sweep = 0.0

    def hit(self, policy_name: str, subject: str, policy: Policy) -> tuple[bool, int, int]:
        """Counts one request. Returns (allowed, remaining, seconds until reset)."""
        now = time.time()
        window = int(now // policy.window_seconds)
        key = (policy_name, subject, window)
        count = self._counts.get(key, 0) + 1
        self._counts[key] = count
        if now - self._last_sweep > 60:
            self._sweep(now)
        reset_in = ceil((window + 1) * policy.window_seconds - now)
        return count <= policy.limit, max(0, policy.limit - count), reset_in

    def _sweep(self, now: float) -> None:
        self._last_sweep = now
        stale = [k for k in self._counts if (k[2] + 1) * POLICIES.get(k[0], POLICIES["global"]).window_seconds < now]
        for k in stale:
            self._counts.pop(k, None)

    def reset(self) -> None:
        self._counts.clear()


store = MemoryStore()


def client_ip(request: Request) -> str:
    """The real client IP. `X-Forwarded-For` is trusted only because uvicorn runs with --proxy-headers
    behind the hosting provider's proxy; uvicorn has already resolved it into request.client."""
    return request.client.host if request.client else "unknown"


class RateLimited(Exception):
    def __init__(self, reset_in: int, message: str) -> None:
        super().__init__(message)
        self.reset_in = reset_in
        self.message = message


def _too_many(reset_in: int, message: str = "Too many requests. Try again shortly.") -> JSONResponse:
    return JSONResponse(error_body("rate_limited", message), status_code=429, headers={"Retry-After": str(reset_in)})


def limit(policy_name: str, *, per: str = "auto", message: str | None = None):
    """FastAPI dependency enforcing a policy. per="ip" | "user" | "auto" (user when signed in, else IP)."""
    policy = POLICIES[policy_name]

    async def _dependency(request: Request) -> None:
        user = getattr(request.state, "user", None)
        if per == "user" or (per == "auto" and user is not None):
            subject = f"u:{user.id}" if user is not None else f"ip:{client_ip(request)}"
        else:
            subject = f"ip:{client_ip(request)}"
        allowed, _, reset_in = store.hit(policy_name, subject, policy)
        if not allowed:
            raise RateLimited(reset_in, message or "Too many requests. Try again shortly.")

    return _dependency


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Global per-IP ceiling for every request (including static files and MCP)."""

    async def dispatch(self, request: Request, call_next) -> Response:
        allowed, _, reset_in = store.hit("global", f"ip:{client_ip(request)}", POLICIES["global"])
        if not allowed:
            return _too_many(reset_in)
        return await call_next(request)


def install_rate_limit_handler(app) -> None:
    @app.exception_handler(RateLimited)
    async def _handler(_: Request, exc: RateLimited) -> JSONResponse:
        return _too_many(exc.reset_in, exc.message)
