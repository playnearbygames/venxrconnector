"""
upstream_trace.py
-----------------
Per-request capture of the ACTUAL upstream Graph API calls a tool makes.

Each MCP tool call fans out into one or more HTTP requests to
`https://graph.facebook.com/...`. We record every one of those (method, full
URL, redacted params) into a request-scoped contextvar so the response envelope
can carry them back to the caller (the LLM service), where they are stored in
the MCPCallLog `upstream_calls` column and shown on the admin dashboard.

Isolation: the contextvar is reset to a fresh list at the start of every HTTP
request by the ASGI HeaderExtractMiddleware, so calls never leak between tool
invocations. Because we mutate the list in place (never reassign), the capture
also survives the `asyncio`/thread boundaries used by the platform code.

Secrets (`access_token`) are always stripped before a call is recorded.
"""

from __future__ import annotations

import contextvars
from typing import Any

# request_id -> is implicit; one list per HTTP request.
_upstream_calls: contextvars.ContextVar[list | None] = contextvars.ContextVar(
    "meta_upstream_calls", default=None
)

_SECRET_PARAM_KEYS = {"access_token", "appsecret_proof"}


def reset() -> None:
    """Start a fresh capture list for the current request. Call once per request."""
    _upstream_calls.set([])


def _redact(params: dict | None) -> dict:
    if not isinstance(params, dict):
        return {}
    return {k: ("***redacted***" if k in _SECRET_PARAM_KEYS else v)
            for k, v in params.items()}


def record(method: str, url: str, params: dict | None = None) -> None:
    """Record one upstream Graph API call (secrets redacted). Never raises."""
    try:
        calls = _upstream_calls.get()
        if calls is None:  # capture not initialised for this context — no-op
            return
        calls.append({
            "method": method,
            "url": url,
            "params": _redact(params),
        })
    except Exception:
        pass


def collect() -> list[dict[str, Any]]:
    """Return the calls recorded so far in this request (a copy)."""
    calls = _upstream_calls.get()
    return list(calls) if calls else []
