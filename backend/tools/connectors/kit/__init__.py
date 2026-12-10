"""The connector kit (ported from venxr v3, adapted to mcp 1.x FastMCP): what every platform connector (one MCP server per platform) shares.

A connector built from the kit gets, on every tool:
- the caller check: the venxr backend's shared key (X-Internal-Key), compared in constant time;
- per-request credentials from headers (X-Platform-Token and platform extras such as X-Developer-Token). They are
  never logged and never stored by the connector;
- the account allow-list: the backend sends the accounts the person switched on (X-Allowed-Accounts). Ids in a
  request are checked with `allow()`, and every result is scanned for rows from any other account;
- a time budget per tool (TOOL_DEADLINE, or the caller's `deadline` up to MAX_DEADLINE): the tool answers or fails
  clearly before it runs out;
- one HTTP client with retries on rate limits and server errors (honouring Retry-After within the budget);
- the same error shape: "<Platform>: <what went wrong> (HTTP <status>)" so the backend can tell a lost login
  (401) from a bad request;
- /healthz and the streamable-HTTP transport (stateless, JSON responses).

Writes: tools registered with `write_tool()` run only when the request carries X-Platform-Write: 1, which the
backend sends only for a change the person approved on a card (modules/ads/live.py) or a bulk sheet they confirmed.
Ad platforms delete nothing, except the create contract's delete_empty (kit/create.py: bulk create's own empty
leftovers). A research or analytics platform whose own API manages workspace objects (Ahrefs projects and keyword lists,
Search Console sites and sitemaps, Adobe Analytics segments and projects) has one change tool for them, registered with
`write_tool(destructive=True)` when it can delete: the same write gate, and the annotation says so. Every ad
platform's write tools share one contract with the Meta connector, so one backend adapter serves them all:
  writable_fields() -> {levels: {campaign|adset|ad: {field: kind}}}
  get_objects(account_id, level, ids) -> {objects: [{id, account_id, name, <field>: value}], errors: {id: {message}}}
  update_objects(account_id, level, items: [{id, params}]) -> {results: [{id, ok, error?}]}
Money fields are integers in the platform's minor unit given by `money_unit` in writable_fields. A field's kind is
"text", "money", "time", "set" (a list where order means nothing), "json" or {"choice": [...]}.

New objects (a platform that can make them): the same kinds describe what may be created, one write tool per level:
  live_creatable_fields() -> {levels: {campaign|adset|ad: {tool: "create_…", about, required: [...], fields: {field: kind},
                                                      notes}}, money_unit}
  create_…(account_id, <fields>) -> {created: [{level, id, name, status}], ...}
Everything is created paused or as a draft: switching it on is a separate, approved change.
"""
from __future__ import annotations

import asyncio
import contextvars
import functools
import hmac
import json
import logging
import os
import random
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from starlette.requests import Request
from starlette.responses import JSONResponse

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s")
for _noisy in ("httpx", "httpcore"):          # request URLs can carry signed links: keep them out of the logs
    logging.getLogger(_noisy).setLevel(logging.WARNING)

READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True)
DESTRUCTIVE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True)
__all__ = ["ApiError", "Call", "Connector", "Context", "ToolError", "current", "short"]


def short(e: Exception) -> str:
    """One line for a per-item error in a write result."""
    return str(e).strip().splitlines()[0][:300] if str(e).strip() else type(e).__name__


class ApiError(Exception):
    """A platform API refused or failed a request."""

    def __init__(self, message: str, status: int = 0, retry_after: int | None = None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after                  # seconds the platform asked us to wait (429), if it said


@dataclass
class Call:
    """One tool call: who is calling, with which credentials, within which budget."""
    tool: str
    headers: dict[str, str]
    token: str
    allowed: frozenset[str] | None
    deadline: float                         # time.monotonic() by which the tool must have answered
    calls: int = 0
    notes: list[str] = field(default_factory=list)
    cut: bool = False                       # a list read stopped at a limit (kit.setup.cut): a setup answer then says truncated

    def header(self, name: str, default: str = "") -> str:
        return self.headers.get(name.lower(), default)

    def left(self) -> float:
        return self.deadline - time.monotonic()


def _request_headers(ctx: Context) -> dict[str, str]:
    """The HTTP headers of the request this tool call came in on (lower-cased names)."""
    try:
        req = ctx.request_context.request
    except (AttributeError, ValueError, LookupError):
        req = None
    headers = getattr(req, "headers", None) or {}
    return {str(k).lower(): str(v) for k, v in headers.items()}


_CALL: contextvars.ContextVar[Call | None] = contextvars.ContextVar("connector_call", default=None)


def current() -> Call:
    c = _CALL.get()
    if c is None:                           # only reachable from code that runs outside a tool
        raise ToolError("No tool call in progress.")
    return c


LONG_WAIT_S = 10                # a 429 asking for longer than this is handed back to the caller, not slept on


def _retry_after(r: httpx.Response) -> int | None:
    """Seconds a 429 asks us to wait: the Retry-After header, else Google's RetryInfo ("45s") in the error body."""
    h = r.headers.get("retry-after", "")
    if h.isdigit():
        return int(h)
    try:
        for d in (r.json().get("error") or {}).get("details") or []:
            if isinstance(d, dict) and d.get("retryDelay"):
                return max(1, int(float(str(d["retryDelay"]).rstrip("s"))))
    except (ValueError, AttributeError):
        pass
    return None


_PARTS = ("errors", "validationErrors", "fieldErrors", "fieldViolations", "violations", "details", "causes")
_WHERE = ("fieldName", "field", "path", "location", "parameter", "name")
_WHAT = ("message", "detail", "description", "reason", "errorMessage", "errorType", "code")


def _reasons(body: dict[str, Any], said: str) -> str:
    """What a platform lists under its headline ("1 validation error(s) occurred": which field, and why). A
    headline alone leaves the person and the model guessing, so the listed reasons are part of the message; a
    body that names none in a shape known here is shown as it is, shortened."""
    out: list[str] = []
    for k in _PARTS:
        v = body.get(k)
        for e in v if isinstance(v, list) else []:
            if isinstance(e, dict):
                where = next((str(e[w]) for w in _WHERE if e.get(w)), "")
                what = next((str(e[w]) for w in _WHAT if e.get(w)), "")
                line = f"{where}: {what}" if where and what else what or where
            else:
                line = str(e) if isinstance(e, str) else ""
            if line and line not in out and line != said:
                out.append(line[:200])
    if out:
        return "; ".join(out[:4])
    rest = {k: v for k, v in body.items() if v not in (None, "", [], {}) and str(v) != said
            and k.lower() not in ("requestid", "request_id", "traceid", "trace_id", "message", "code", "status")}
    return json.dumps(rest, ensure_ascii=False, default=str)[:300] if rest and "validation" in said.lower() else ""


def _message(r: httpx.Response) -> str:
    """The most useful line from a platform's error body (Google, Amazon and generic shapes)."""
    try:
        body = r.json()
    except ValueError:
        return (r.text or "").strip()[:200] or f"HTTP {r.status_code}"
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            for d in err.get("details") or []:
                for e in d.get("errors") or []:
                    if e.get("message"):
                        return str(e["message"])
            return str(err.get("message") or err.get("status") or f"HTTP {r.status_code}")
        if isinstance(err, str):
            return str(body.get("error_description") or err)
        for k in ("details", "detail", "message", "description", "errorDescription", "errorMessage", "code"):
            if body.get(k) and not isinstance(body[k], (list, dict)):
                said = str(body[k])
                why = _reasons(body, said)
                return f"{said} ({why})" if why else said
        why = _reasons(body, "")
        if why:
            return why
    return f"HTTP {r.status_code}"


class Connector:
    """One platform's MCP server. Tools are plain async functions decorated with `@connector.tool()`."""

    def __init__(self, platform: str, label: str, *, instructions: str, version: str = "1.0.0",
                 account_key: str = "account_id", normalize_account: Callable[[str], str] | None = None):
        self.platform = platform
        self.label = label
        self.account_key = account_key
        self.norm = normalize_account or (lambda v: str(v).strip())
        self.log = logging.getLogger(f"connector.{platform}")
        self.internal_key = os.getenv("MCP_INTERNAL_KEY", "")
        self.tool_deadline = float(os.getenv("TOOL_DEADLINE", "80"))
        self.max_deadline = float(os.getenv("MAX_DEADLINE", "600"))
        self.max_rows = int(os.getenv("MAX_ROWS", "20000"))
        self.mcp = FastMCP(f"venxr-{platform}", instructions=instructions, stateless_http=True, json_response=True)
        self._http: dict[int, httpx.AsyncClient] = {}

        @self.mcp.custom_route("/healthz", methods=["GET"])
        async def healthz(_: Request) -> JSONResponse:
            return JSONResponse({"ok": True, "platform": platform})

    # ------------------------------------------------------------------ the guard every tool runs inside
    def tool(self, *, deadline_arg: str | None = None):
        """Register a read tool. The wrapped function keeps its signature (the MCP schema comes from it)."""
        def deco(fn):
            @functools.wraps(fn)
            async def wrapper(ctx: Context, *a, **kw):
                return await self._run(fn, ctx, a, kw, kw.get(deadline_arg) if deadline_arg else None)
            return self.mcp.tool(annotations=READ)(wrapper)
        return deco

    def write_tool(self, *, destructive: bool = False):
        """Register a tool that changes objects: refused unless the request carries X-Platform-Write: 1.
        destructive: it can delete (its annotation says so)."""
        def deco(fn):
            @functools.wraps(fn)
            async def wrapper(ctx: Context, *a, **kw):
                return await self._run(fn, ctx, a, kw, 240, write=True)
            return self.mcp.tool(annotations=DESTRUCTIVE if destructive else WRITE)(wrapper)
        return deco

    async def _run(self, fn, ctx: Context, a, kw, asked: Any, write: bool = False) -> Any:
        h = _request_headers(ctx)
        if not self.internal_key or not hmac.compare_digest(h.get("x-internal-key", ""), self.internal_key):
            raise ToolError("Unauthorized caller.")
        if write and h.get("x-platform-write") != "1":
            raise ToolError("This session can't change objects.")
        token = h.get("x-platform-token", "")
        if not token:
            raise ToolError(f"{self.label} is not connected. Ask the user to connect it on the dashboard.")
        raw = h.get("x-allowed-accounts")
        allowed = None if raw is None else frozenset(self.norm(x) for x in raw.split(",") if x.strip() and x != "-")
        budget = self.tool_deadline
        if asked:
            try:
                budget = max(10.0, min(float(asked), self.max_deadline))
            except (TypeError, ValueError):
                pass
        call = Call(fn.__name__, h, token, allowed, time.monotonic() + budget)
        tok = _CALL.set(call)
        t0 = time.perf_counter()
        try:
            async with asyncio.timeout(budget + 5):
                out = await fn(ctx, *a, **kw)
        except ApiError as e:
            # how long the platform asked us to wait travels in the words: the read gate holds for that long, not a guess
            wait = f" (retry after {int(e.retry_after)}s)" if e.status == 429 and e.retry_after else ""
            raise ToolError(f"{self.label}: {e}{wait} (HTTP {e.status})" if e.status else f"{self.label}: {e}") from None
        except TimeoutError:
            raise ToolError(f"{self.label} did not finish within {int(budget)}s. Ask for less data: a shorter "
                            "date range, fewer dimensions or fewer accounts.") from None
        finally:
            _CALL.reset(tok)
            self.log.info("tool=%s api_calls=%s ms=%d", fn.__name__, call.calls, (time.perf_counter() - t0) * 1000)
        if allowed is not None:
            bad = self._leak(out, allowed)
            if bad:
                self.log.warning("refused a result from %s: account %s isn't allowed", fn.__name__, bad)
                raise ToolError(f"This includes data from {bad}, which the user hasn't enabled for AI access.")
        if call.notes and isinstance(out, dict):
            out.setdefault("notes", []).extend(call.notes)
        if call.cut and isinstance(out, dict) and "truncated" in out:
            out["truncated"] = True                 # whatever the tool computed: a list it read was cut at a limit
        return out

    def _leak(self, obj: Any, allowed: frozenset[str], depth: int = 0) -> str | None:
        """The first account id in a result that isn't allowed, if any."""
        if depth > 8:
            return None
        if isinstance(obj, dict):
            v = obj.get(self.account_key)
            if isinstance(v, (str, int)) and str(v).strip() and self.norm(str(v)) not in allowed:
                return self.norm(str(v))
            for x in obj.values():
                if isinstance(x, (dict, list)):
                    bad = self._leak(x, allowed, depth + 1)
                    if bad:
                        return bad
        elif isinstance(obj, list):
            for x in obj:
                bad = self._leak(x, allowed, depth + 1)
                if bad:
                    return bad
        return None

    def allow(self, account_id: Any) -> str:
        """Check one account id against the person's allow-list; returns it normalised."""
        aid = self.norm(str(account_id or ""))
        if not aid:
            raise ToolError("An account id is needed.")
        allowed = current().allowed
        if allowed is not None and aid not in allowed:
            raise ToolError(f"{aid} isn't enabled for AI access by the user.")
        return aid

    def only_allowed(self, rows: list[dict[str, Any]], key: str = "id") -> list[dict[str, Any]]:
        """For listing tools: drop accounts the person didn't switch on (when the backend sent a list)."""
        allowed = current().allowed
        return rows if allowed is None else [r for r in rows if self.norm(str(r.get(key, ""))) in allowed]

    # ------------------------------------------------------------------ HTTP to the platform
    def http(self) -> httpx.AsyncClient:
        loop = id(asyncio.get_running_loop())
        c = self._http.get(loop)
        if c is None or c.is_closed:
            for k in [k for k in self._http if k != loop]:
                self._http.pop(k, None)
            c = self._http[loop] = httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=10.0))
        return c

    async def request(self, method: str, url: str, *, retries: int = 3, ok: tuple[int, ...] = (), **kw) -> httpx.Response:
        """One API request within the call's budget. Retries 429 and 5xx with backoff; raises ApiError otherwise.
        Statuses in `ok` are returned to the caller instead of raised (e.g. Amazon's 425 duplicate report)."""
        call = current()
        for attempt in range(retries + 1):
            left = call.left()
            if left <= 1:
                raise TimeoutError
            call.calls += 1
            try:
                r = await self.http().request(method, url, timeout=httpx.Timeout(min(60.0, left), connect=10.0), **kw)
            except httpx.HTTPError as e:
                if attempt == retries:
                    raise ApiError(f"couldn't reach the API ({type(e).__name__})") from None
                await asyncio.sleep(min(1.0 + attempt, max(0.0, call.left() - 1)))
                continue
            if r.status_code < 400 or r.status_code in ok:
                return r
            if r.status_code == 429 and (_retry_after(r) or 0) > LONG_WAIT_S:
                # told to wait long: sleeping here would hold the call, an instant retry only spends more quota. The caller decides.
                raise ApiError(_message(r), 429, _retry_after(r))
            if r.status_code in (429, 500, 502, 503, 504) and attempt < retries:
                wait = 1.5 * (attempt + 1) + random.random()        # nosec B311 - jitter, not security
                try:
                    wait = max(wait, float(r.headers.get("retry-after", "0")))
                except ValueError:
                    pass
                if wait < call.left() - 2:
                    await asyncio.sleep(wait)
                    continue
            raise ApiError(_message(r), r.status_code, _retry_after(r) if r.status_code == 429 else None)
        raise ApiError("the API kept failing")

    async def json(self, method: str, url: str, **kw) -> Any:
        r = await self.request(method, url, **kw)
        try:
            return r.json() if r.content else {}
        except ValueError:
            raise ApiError("the API sent an answer that isn't JSON", r.status_code) from None

    # ------------------------------------------------------------------ results
    def rows_out(self, rows: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
        """The common result shape for tabular reads, capped at MAX_ROWS."""
        cap = self.max_rows
        out = {"rows": rows[:cap], "row_count": min(len(rows), cap), "truncated": len(rows) > cap, **extra}
        if len(rows) > cap:
            out["truncated_note"] = f"Only the first {cap} of {len(rows)} rows are returned; narrow the request."
        return out

    def app(self):
        """The connector's streamable-HTTP ASGI app (served at /mcp), for a host that mounts several connectors.
        Each call builds a fresh session manager (FastMCP runs one only once), so a host can be built again."""
        self.mcp._session_manager = None
        return self.mcp.streamable_http_app()

    def run(self, default_port: int = 8000) -> None:
        if not self.internal_key:
            raise SystemExit("MCP_INTERNAL_KEY is not set.")
        self.mcp.settings.host = os.getenv("HOST", "127.0.0.1")
        self.mcp.settings.port = int(os.getenv("PORT", str(default_port)))
        self.mcp.run("streamable-http")
