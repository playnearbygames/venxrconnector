"""
upstream_trace.py
-----------------
Per-request capture of the ACTUAL upstream Google Ads API calls a tool makes.

The Google Ads API is gRPC (not REST), so there is no HTTP URL. We normalise
each call to the same shape used by the Meta MCP so the admin dashboard can
render both uniformly:

    {"method": "GoogleAdsService.SearchStream",
     "url":    "customers/<cid>/googleAds:searchStream",
     "params": {"customer_id": "...", "query": "SELECT ... "}}

Calls are recorded into a request-scoped contextvar (reset once per HTTP request
by the ASGI HeaderExtractMiddleware) and attached to the tool response envelope
as the top-level `_upstream_calls` key. Because the list is mutated in place, the
capture survives the `asyncio.to_thread` boundary the platform code runs sync
gRPC on. No secrets (the refresh token) ever pass through here; credential-like
extra keys are redacted anyway.
"""

from __future__ import annotations

import contextvars
from typing import Any

_upstream_calls: contextvars.ContextVar[list | None] = contextvars.ContextVar(
    "google_ads_upstream_calls", default=None
)

# Credential-like keys are never recorded, even if a caller passes one as an
# extra (defence in depth: today no call site does).
_SECRET_PARAM_KEYS = {
    "refresh_token", "access_token", "developer_token", "client_secret",
    "client_id", "token", "authorization",
}

# Google Ads API version for the synthetic resource path (display only).
_API_VER = "v18"


def reset() -> None:
    """Start a fresh capture list for the current request. Call once per request."""
    _upstream_calls.set([])


def record(method: str, customer_id: str = "", query: str = "", **extra: Any) -> None:
    """Record one upstream Google Ads API call. Never raises."""
    try:
        calls = _upstream_calls.get()
        if calls is None:
            return
        cid = str(customer_id or "").strip()
        # Synthetic REST-style resource path so the URL column is meaningful.
        if "Search" in method:
            path = f"{_API_VER}/customers/{cid}/googleAds:searchStream"
        elif "Mutate" in method or method.endswith("Service"):
            path = f"{_API_VER}/customers/{cid}/{method}"
        else:
            path = f"{_API_VER}/customers/{cid}"
        params: dict[str, Any] = {"customer_id": cid}
        if query:
            params["query"] = " ".join(str(query).split())  # collapse whitespace
        params.update({k: ("***redacted***" if k.lower() in _SECRET_PARAM_KEYS else v)
                       for k, v in extra.items()})
        calls.append({"method": method, "url": path, "params": params})
    except Exception:
        pass


def collect() -> list[dict[str, Any]]:
    """Return the calls recorded so far in this request (a copy)."""
    calls = _upstream_calls.get()
    return list(calls) if calls else []
