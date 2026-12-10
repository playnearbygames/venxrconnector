"""Client for the private tool services (backend/tools/meta_tools on :8811, google_tools on :8812).

Both run FastMCP in stateless Streamable HTTP mode: every request is one JSON-RPC POST. One shared
httpx.AsyncClient keeps connections to them alive, and the tool list is cached, so a tool call costs a single
local round trip.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx

from app.core.config import get_settings

log = logging.getLogger("venxr.tools")
ToolPlatform = Literal["meta", "google"]
_LABEL = {"meta": "Meta", "google": "Google Ads"}
_TOKEN_HEADER = {"meta": "x-meta-token", "google": "x-google-ads-token"}

_client: httpx.AsyncClient | None = None
_ids = itertools.count(1)


class ToolsUnavailable(Exception):
    """The tool service couldn't be reached or didn't answer in time."""


def _url(platform: ToolPlatform) -> str:
    s = get_settings()
    port = s.meta_tools_port if platform == "meta" else s.google_tools_port
    return f"http://127.0.0.1:{port}/mcp"


def client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(
            timeout=httpx.Timeout(get_settings().tools_timeout_seconds, connect=3.0),
            limits=httpx.Limits(max_connections=100, max_keepalive_connections=20),
            headers={"content-type": "application/json", "accept": "application/json, text/event-stream"},
        )
    return _client


async def close_client() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
    _client = None


async def _rpc(
    platform: ToolPlatform,
    method: str,
    params: dict,
    headers: dict[str, str] | None = None,
    timeout_s: float | None = None,
) -> Any:
    return await rpc(_url(platform), _LABEL[platform], method, params, headers, timeout_s)


async def rpc(
    url: str,
    label: str,
    method: str,
    params: dict,
    headers: dict[str, str] | None = None,
    timeout_s: float | None = None,
) -> Any:
    """One JSON-RPC request to a stateless MCP tool service; returns its `result`."""
    rid = next(_ids)
    try:
        res = await client().post(
            url,
            json={"jsonrpc": "2.0", "id": rid, "method": method, "params": params},
            headers=headers or {},
            timeout=timeout_s or get_settings().tools_timeout_seconds,
        )
    except httpx.TimeoutException as e:
        raise ToolsUnavailable(f"{label} tools service timed out") from e
    except httpx.HTTPError as e:
        raise ToolsUnavailable(f"{label} tools service is unreachable") from e
    if res.status_code >= 400:
        raise ToolsUnavailable(f"{label} tools service returned HTTP {res.status_code}")

    # Either a plain JSON-RPC response or an SSE stream of `data:` events; pick the reply to our id.
    if "text/event-stream" in res.headers.get("content-type", ""):
        messages = [_safe_json(line[5:].strip()) for line in res.text.splitlines() if line.startswith("data:")]
    else:
        messages = [_safe_json(res.text)]
    reply = next((m for m in messages if isinstance(m, dict) and m.get("id") == rid), None)
    if reply is None:
        raise ToolsUnavailable(f"{label} tools service sent no response")
    if reply.get("error"):
        raise RuntimeError(reply["error"].get("message") or f"{label} tools service error")
    return reply.get("result")


def _safe_json(s: str) -> Any:
    try:
        return json.loads(s)
    except (ValueError, TypeError):
        return None


# ---------------- tools/list (cached) ----------------

_LIST_TTL = 300.0
_RETRY_AFTER_FAILURE = 15.0
_WRITE_RE = re.compile(
    r"_(create|update|upload|reserve|delete|pause|enable|archive|remove|add|set|apply|dismiss|attach|link)(_|$)"
)
_DESTRUCTIVE_RE = re.compile(r"_(update|delete|pause|archive|remove|dismiss)(_|$)")


@dataclass
class _Cache:
    tools: list[dict[str, Any]] = field(default_factory=list)
    names: set[str] = field(default_factory=set)
    at: float = 0.0
    failed_at: float = 0.0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


_cache: dict[ToolPlatform, _Cache] = {"meta": _Cache(), "google": _Cache()}


def is_write_tool(name: str) -> bool:
    return bool(_WRITE_RE.search(name))


def _dedent(doc: str) -> str:
    lines = doc.replace("\t", "    ").split("\n")
    indents = [len(line) - len(line.lstrip()) for line in lines[1:] if line.strip()]
    pad = min(indents) if indents else 0
    return "\n".join(
        line.strip() if i == 0 else line[min(pad, len(line) - len(line.lstrip())) :] for i, line in enumerate(lines)
    ).strip()


def _prepare(tool: dict[str, Any]) -> dict[str, Any]:
    """Cleans the Python docstring and adds read/write hints so MCP clients ask before running changes."""
    name = tool["name"]
    writes = is_write_tool(name)
    annotations = {
        "readOnlyHint": not writes,
        "destructiveHint": writes and bool(_DESTRUCTIVE_RE.search(name)),
        "openWorldHint": True,
    }
    annotations.update(tool.get("annotations") or {})
    return {**tool, "description": _dedent(tool.get("description") or ""), "annotations": annotations}


async def list_tools(platform: ToolPlatform) -> list[dict[str, Any]] | None:
    """The service's tools, or None if it can't be reached (a stale list is served if we have one)."""
    c = _cache[platform]
    now = time.monotonic()
    if c.tools and now - c.at < _LIST_TTL:
        return c.tools
    if not c.tools and now - c.failed_at < _RETRY_AFTER_FAILURE:
        return None
    async with c.lock:
        if c.tools and time.monotonic() - c.at < _LIST_TTL:
            return c.tools
        try:
            result = await _rpc(platform, "tools/list", {}, timeout_s=10.0)
            c.tools = [_prepare(t) for t in result.get("tools", [])]
            c.names = {t["name"] for t in c.tools}
            c.at = time.monotonic()
        except (ToolsUnavailable, RuntimeError, AttributeError) as e:
            c.failed_at = time.monotonic()
            log.warning("%s tools/list failed: %s%s", platform, e, " (serving cached list)" if c.tools else "")
    return c.tools or None


async def tool_names() -> dict[str, list[str]]:
    """Names of the tools the AI gets, per platform (empty list when a service is off)."""
    s = get_settings()
    meta, google = await asyncio.gather(list_tools("meta"), list_tools("google") if s.enable_google else _none())
    return {"meta": [t["name"] for t in meta or []], "google": [t["name"] for t in google or []]}


async def _none() -> None:
    return None


def platform_of(name: str) -> ToolPlatform | None:
    for p in ("meta", "google"):
        if name in _cache[p].names:  # type: ignore[index]
            return p  # type: ignore[return-value]
    return None


# ---------------- tools/call ----------------

_RECONNECT_RE = re.compile(
    r"invalid_grant|token has been expired or revoked|reconnect_token|OAuthException.*(190|102|463|467)", re.I
)


@dataclass
class ToolOutcome:
    result: dict[str, Any]
    error: str | None
    reconnect: bool
    upstream_calls: list[Any] | None


async def call_tool(platform: ToolPlatform, name: str, args: dict[str, Any], token: str) -> ToolOutcome:
    """Runs a tool with the user's platform token. `_upstream_calls` is moved out of the result into the trace."""
    result = await _rpc(
        platform, "tools/call", {"name": name, "arguments": args}, headers={_TOKEN_HEADER[platform]: token}
    )
    error: str | None = None
    reconnect = False
    upstream: list[Any] | None = None
    content: list[dict[str, Any]] = []
    for c in result.get("content") or []:
        if c.get("type") != "text":
            content.append(c)
            continue
        parsed = _safe_json(c.get("text", ""))
        if not isinstance(parsed, dict):
            content.append(c)
            continue
        trace = parsed.pop("_upstream_calls", None)
        if isinstance(trace, list):
            upstream = [*(upstream or []), *trace]
        # Meta reports failures as {success:false, error:{…}}; Google as a flat {error:"…"}.
        if parsed.get("success") is False or (parsed.get("error") and parsed.get("success") is not True):
            e = parsed.get("error")
            error = (
                (f"{e}: {parsed['message']}" if parsed.get("message") else e)
                if isinstance(e, str)
                else ((e or {}).get("message") or parsed.get("message") or "Tool failed")
            )
            reconnect = (
                parsed.get("recovery") == "reconnect_token"
                or (isinstance(e, dict) and e.get("recovery") == "reconnect_token")
                or bool(_RECONNECT_RE.search(str(error)))
            )
        content.append({**c, "text": json.dumps(parsed)} if trace is not None else c)
    if result.get("isError") and not error:
        first = next((c.get("text") for c in result.get("content") or [] if c.get("type") == "text"), None)
        error = first or "Tool failed"
        reconnect = bool(_RECONNECT_RE.search(error))
    structured = result.get("structuredContent")
    if isinstance(structured, dict) and "_upstream_calls" in structured:
        trace = structured.pop("_upstream_calls")
        if upstream is None and isinstance(trace, list):
            upstream = trace
    return ToolOutcome({**result, "content": content}, error, reconnect, upstream)


async def reachable(platform: ToolPlatform) -> bool:
    try:
        await _rpc(platform, "tools/list", {}, timeout_s=2.0)
        return True
    except (ToolsUnavailable, RuntimeError):
        return False
