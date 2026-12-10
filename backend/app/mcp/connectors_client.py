"""Client for the platform connectors process (backend/tools/connectors/host.py on 127.0.0.1:CONNECTORS_PORT).

Every platform is its own MCP server at /<platform>/mcp. The AI sees each tool under a platform prefix
("linkedin_ads_run_report"), because every connector has the same shared tools (list_accounts, run_report, …).
Tool lists are cached; a tool call is one local JSON-RPC round trip carrying the person's credentials in headers.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any

from app.core.config import get_settings
from app.mcp import tools_client
from app.mcp.tools_client import ToolsUnavailable

log = logging.getLogger("venxr.connectors")

_LIST_TTL = 300.0
_RETRY_AFTER_FAILURE = 15.0
_STATUS = re.compile(r"\(HTTP (\d{3})\)\s*$")
_TOOL_PREFIX = re.compile(r"^Error executing tool [\w.-]+:\s*")


def url(platform: str) -> str:
    return f"http://127.0.0.1:{get_settings().connectors_port}/{platform}/mcp"


def public_name(platform: str, tool: str) -> str:
    """The name the AI sees. Tools already named after their platform (ahrefs_query) keep their name."""
    return tool if tool.startswith(f"{platform}_") else f"{platform}_{tool}"


def _label(platform: str) -> str:
    from app.services.platforms.registry import SPECS

    s = SPECS.get(platform)
    return s.name if s else platform


@dataclass
class _Cache:
    tools: list[dict[str, Any]] = field(default_factory=list)
    names: dict[str, str] = field(default_factory=dict)  # public name -> connector's own name
    writes: set[str] = field(default_factory=set)  # connector names that change things
    at: float = 0.0
    failed_at: float = 0.0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


_cache: dict[str, _Cache] = {}


def _prepare(platform: str, tool: dict[str, Any]) -> dict[str, Any]:
    label = _label(platform)
    ann = {"openWorldHint": True, **(tool.get("annotations") or {})}
    ann.setdefault("readOnlyHint", False)
    desc = tools_client._dedent(tool.get("description") or "")
    return {
        **tool,
        "name": public_name(platform, tool["name"]),
        "title": tool.get("title") or f"{label}: {tool['name'].replace('_', ' ')}",
        "description": f"[{label}] {desc}",
        "annotations": ann,
    }


async def list_tools(platform: str) -> list[dict[str, Any]] | None:
    """The platform's tools as the AI sees them, or None when the connectors process can't be reached."""
    c = _cache.setdefault(platform, _Cache())
    now = time.monotonic()
    if c.tools and now - c.at < _LIST_TTL:
        return c.tools
    if not c.tools and now - c.failed_at < _RETRY_AFTER_FAILURE:
        return None
    async with c.lock:
        if c.tools and time.monotonic() - c.at < _LIST_TTL:
            return c.tools
        try:
            result = await tools_client.rpc(url(platform), _label(platform), "tools/list", {}, timeout_s=10.0)
            raw = result.get("tools", [])
            c.tools = [_prepare(platform, t) for t in raw]
            c.names = {public_name(platform, t["name"]): t["name"] for t in raw}
            c.writes = {t["name"] for t in raw if not (t.get("annotations") or {}).get("readOnlyHint")}
            c.at = time.monotonic()
        except (ToolsUnavailable, RuntimeError, AttributeError) as e:
            c.failed_at = time.monotonic()
            log.warning("%s tools/list failed: %s%s", platform, e, " (serving cached list)" if c.tools else "")
    return c.tools or None


def resolve(name: str) -> tuple[str, str] | None:
    """(platform, connector tool name) for a public tool name from a cached list."""
    for platform, c in _cache.items():
        own = c.names.get(name)
        if own:
            return platform, own
    return None


def is_write(platform: str, tool: str) -> bool:
    c = _cache.get(platform)
    return bool(c and tool in c.writes)


@dataclass
class CallOutcome:
    result: dict[str, Any]  # the MCP tools/call result, as the AI gets it
    data: dict[str, Any] | None  # the structured answer, when there is one
    error: str | None
    status: int  # the platform's HTTP status when the connector reported one
    reconnect: bool  # the platform refused the login (HTTP 401)


async def call(platform: str, tool: str, args: dict[str, Any], headers: dict[str, str]) -> CallOutcome:
    """Runs one connector tool. Raises ToolsUnavailable when the connectors process can't be reached."""
    timeout = max(get_settings().tools_timeout_seconds, 300.0)  # some platforms prepare reports for minutes
    result = await tools_client.rpc(
        url(platform),
        _label(platform),
        "tools/call",
        {"name": tool, "arguments": {k: v for k, v in args.items() if v is not None}},
        headers=headers,
        timeout_s=timeout,
    )
    texts = [c.get("text", "") for c in result.get("content") or [] if c.get("type") == "text"]
    if result.get("isError"):
        text = _TOOL_PREFIX.sub("", " ".join(texts).strip()) or f"{_label(platform)} tool failed"
        m = _STATUS.search(text)
        status = int(m.group(1)) if m else 0
        clean = {**result, "content": [{"type": "text", "text": text}]}
        return CallOutcome(clean, None, text, status, status == 401)
    data = result.get("structuredContent")
    if not isinstance(data, dict):
        data = None
        for t in texts:
            try:
                parsed = json.loads(t)
            except (ValueError, TypeError):
                continue
            if isinstance(parsed, dict):
                data = parsed
                break
    if isinstance(data, dict) and isinstance(data.get("result"), dict) and len(data) == 1:
        data = data["result"]  # FastMCP wraps non-object return types as {"result": …}
    return CallOutcome(result, data, None, 0, False)


async def reachable() -> bool:
    try:
        await tools_client.rpc(url("ga4"), "Connectors", "tools/list", {}, timeout_s=2.0)
        return True
    except (ToolsUnavailable, RuntimeError):
        return False


async def tool_names() -> dict[str, list[str]]:
    """Public tool names per platform (empty list while the connectors process is off)."""
    from app.services.platforms.registry import SPECS

    lists = await asyncio.gather(*(list_tools(p) for p in SPECS))
    return {p: [t["name"] for t in tools or []] for p, tools in zip(SPECS, lists, strict=True)}
