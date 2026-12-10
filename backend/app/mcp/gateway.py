"""The MCP server behind /mcp: authentication, the JSON-RPC methods (initialize, ping, tools/list, tools/call),
plan enforcement, reconnect handling and per-call tracing.

Stateless Streamable HTTP with JSON responses: every POST carries complete JSON-RPC messages and gets the
replies in one JSON body, so the small method surface is implemented here directly (no session state).
Tool calls go to the private tool services (tools_client); when a service is down, each platform falls back to
a built-in read-only campaigns tool.

Every tools/call goes through app/metering (plan check, run, one logged and counted tool_calls row); this
module only finds the tool and knows how to run it for each platform.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

from mcp.shared.version import SUPPORTED_PROTOCOL_VERSIONS
from mcp.types import LATEST_PROTOCOL_VERSION
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import sessionmaker
from app.core.middleware import utcnow
from app.core.security import decrypt
from app.db.models import Connection
from app.mcp import connectors_client, oauth_provider, tools_client
from app.mcp.account_filter import hide_disabled_accounts
from app.mcp.calls import McpContext, Outcome, UserActionRequired, text_result
from app.metering import ToolCall, metered, recorder
from app.metering import meter as metering
from app.services import connections, google, mcp_links, meta, usage
from app.services.connections import ProviderError
from app.services.platforms import tokens
from app.services.platforms.registry import LABELS, SPECS
from app.services.subscriptions import plan_for

log = logging.getLogger("venxr.mcp")

SERVER_INFO = {"name": "venxr-ads", "version": "2.0.0"}
INSTRUCTIONS = (
    "Tools for the user's connected ad accounts (Meta: Facebook/Instagram; Google Ads when connected): list accounts, "
    "campaigns, ad sets / ad groups, ads, creatives, keywords and audiences; read performance insights; and create or "
    "update campaigns, ads and budgets. Other platforms the user connected (DV360, CM360, SA360, Amazon, Microsoft, "
    "LinkedIn, Snapchat, X, Pinterest, The Trade Desk, ChatGPT Ads, Flipkart, DoubleVerify, AppsFlyer, Adjust, GA4, "
    "Adobe Analytics, Search Console, Ahrefs, Shopify) have tools named after them, such as linkedin_ads_run_report; "
    "start with their list_accounts (or list_advertisers / list_profiles / list_properties) tool. "
    "Create/update/pause/remove tools change live ads and can spend money: always "
    "confirm the exact change with the user before calling one, and create new campaigns paused unless the user "
    "explicitly asks otherwise. If a tool says an account is not enabled or a limit was reached, tell the user exactly "
    "what it says; do not retry with another account."
)
PLATFORM_LABEL = LABELS
Platform = str  # meta | google | a key of SPECS


def _dashboard_url() -> str:
    return f"{get_settings().base_url}/dashboard"


def _pricing_url() -> str:
    return f"{get_settings().base_url}/pricing"


# ============================================================================
# Context and authentication
# ============================================================================


AuthProblem = Literal["missing", "invalid_link", "invalid_token", "suspended"]
_BEARER_RE = re.compile(r"^Bearer\s+(\S+)\s*$", re.I)


async def authenticate(
    db: AsyncSession, path_secret: str | None, authorization: str | None, user_agent: str | None
) -> McpContext | AuthProblem:
    """Three ways in: the secret in the URL, the same secret as a bearer token, or an OAuth access token."""
    m = _BEARER_RE.match(authorization or "")
    bearer = m.group(1) if m else None
    ua = (user_agent or "")[:500] or None
    secret = path_secret if path_secret is not None else (bearer if mcp_links.looks_like_secret(bearer) else None)
    if secret is not None:
        found = await mcp_links.resolve_secret(db, secret)
        if found is None:
            return "invalid_link"
        token, user = found
        if user.suspended_at is not None:
            return "suspended"
        recorder.touch("link", token.id)
        return McpContext(user.id, "link", token.id, None, None, ua)
    if not bearer:
        return "missing"
    verified = await oauth_provider.verify_access_token(db, bearer)
    if verified is None:
        return "invalid_token"
    info, user = verified
    if user.suspended_at is not None:
        return "suspended"
    recorder.touch("oauth", info.token_id)
    return McpContext(user.id, "oauth", None, info.token_id, (info.client_name or info.client_id)[:200], ua)


async def _mark_reconnect(conn_id: uuid.UUID, message: str) -> None:
    async with sessionmaker()() as db:
        await connections.mark_needs_reconnect(db, conn_id, message)
        await db.commit()


async def _require_connection(db: AsyncSession, user_id: uuid.UUID, platform: Platform) -> Connection:
    label = PLATFORM_LABEL[platform]
    conn = await connections.get_connection(db, user_id, platform)
    if conn is None:
        raise UserActionRequired(
            f"{label} is not connected for this user. Ask them to connect it at {_dashboard_url()}"
        )
    if conn.status == "needs_reconnect":
        raise UserActionRequired(
            f"The {label} connection has expired or was revoked. Ask the user to reconnect it at {_dashboard_url()}"
        )
    return conn


async def _meta_token(conn: Connection) -> str:
    if conn.token_expires_at is not None and conn.token_expires_at < utcnow():
        await _mark_reconnect(conn.id, "Meta token expired")
        raise UserActionRequired(f"The Meta connection expired. Ask the user to reconnect it at {_dashboard_url()}")
    return decrypt(conn.access_token_enc)


async def _google_refresh_token(conn: Connection) -> str:
    """The Google tools service builds its own client from the user's refresh token."""
    if not conn.refresh_token_enc:
        await _mark_reconnect(conn.id, "No Google refresh token stored")
        raise UserActionRequired(f"The Google Ads connection needs to be reconnected at {_dashboard_url()}")
    return decrypt(conn.refresh_token_enc)


async def _load_connection(user_id: uuid.UUID, platform: Platform) -> Connection:
    async with sessionmaker()() as db:
        return await _require_connection(db, user_id, platform)


async def _with_connection(conn: Connection, platform: Platform, fn: Callable[[], Awaitable[Any]]) -> Any:
    """Runs a provider call; if the provider says the credentials are dead, flags the connection."""
    try:
        return await fn()
    except ProviderError as e:
        if e.reconnect:
            await _mark_reconnect(conn.id, e.message)
            raise UserActionRequired(
                f"{e.message}\nThe {PLATFORM_LABEL[platform]} connection needs to be reconnected at {_dashboard_url()}"
            ) from e
        raise


# ============================================================================
# Built-in fallback tools (used when a tool service is off or unreachable)
# ============================================================================

EffectiveStatus = Literal["ACTIVE", "PAUSED", "DELETED", "ARCHIVED", "IN_PROCESS", "WITH_ISSUES", "CAMPAIGN_PAUSED"]


class MetaCampaignsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ad_account_id: str | None = Field(
        None, max_length=64, description='Limit to one ad account, e.g. "act_1234567890" or "1234567890".'
    )
    effective_status: list[EffectiveStatus] | None = Field(
        None, max_length=10, description="Only return campaigns with these effective statuses."
    )
    max_accounts: int | None = Field(None, ge=1, le=200, description="Max ad accounts to scan (default 50).")
    max_campaigns_per_account: int | None = Field(None, ge=1, le=2000, description="Default 500.")


class GoogleCampaignsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    customer_id: str | None = Field(
        None, max_length=32, description='Limit to one Google Ads customer ID, e.g. "123-456-7890".'
    )
    login_customer_id: str | None = Field(
        None, max_length=32, description="Manager (MCC) ID to access customer_id through. Usually auto-detected."
    )
    include_removed: bool | None = Field(None, description="Include REMOVED campaigns (default false).")
    max_accounts: int | None = Field(None, ge=1, le=200, description="Max accounts to scan (default 50).")
    max_campaigns_per_account: int | None = Field(None, ge=1, le=10000, description="Default 1000.")


async def _meta_campaigns(ctx: McpContext, a: MetaCampaignsArgs) -> Any:
    conn = await _load_connection(ctx.user_id, "meta")
    token = await _meta_token(conn)
    return await _with_connection(
        conn,
        "meta",
        lambda: meta.get_campaigns(
            token,
            ad_account_id=a.ad_account_id,
            effective_status=a.effective_status,
            max_accounts=a.max_accounts or 50,
            max_campaigns_per_account=a.max_campaigns_per_account or 500,
        ),
    )


async def _google_campaigns(ctx: McpContext, a: GoogleCampaignsArgs) -> Any:
    conn = await _load_connection(ctx.user_id, "google")

    async def run() -> Any:
        async with sessionmaker()() as db:
            token = await connections.google_access_token(db, conn)
            await db.commit()
        return await google.get_campaigns(
            token,
            customer_id=a.customer_id,
            login_customer_id=a.login_customer_id,
            include_removed=bool(a.include_removed),
            max_accounts=a.max_accounts or 50,
            max_campaigns_per_account=a.max_campaigns_per_account or 1000,
        )

    return await _with_connection(conn, "google", run)


@dataclass(frozen=True)
class LocalTool:
    name: str
    platform: Platform
    title: str
    description: str
    args: type[BaseModel]
    run: Callable[[McpContext, Any], Awaitable[Any]]

    def definition(self) -> dict[str, Any]:
        schema = self.args.model_json_schema()
        schema.pop("title", None)
        for prop in schema.get("properties", {}).values():
            prop.pop("title", None)
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": schema,
            "annotations": {"readOnlyHint": True, "openWorldHint": True},
        }


META_CAMPAIGNS = LocalTool(
    "meta_get_campaigns",
    "meta",
    "Get Meta Ads campaigns",
    "Lists campaigns from the user's connected Meta (Facebook/Instagram) ad accounts. With no arguments, returns "
    "campaigns for every ad account the user can access, grouped by account.",
    MetaCampaignsArgs,
    _meta_campaigns,
)
GOOGLE_CAMPAIGNS = LocalTool(
    "google_ads_get_campaigns",
    "google",
    "Get Google Ads campaigns",
    "Lists campaigns from the user's connected Google Ads accounts, including client accounts under manager (MCC) "
    "accounts. With no arguments, returns campaigns for every reachable account, grouped by account. Removed "
    "campaigns are excluded unless include_removed is true.",
    GoogleCampaignsArgs,
    _google_campaigns,
)


# ============================================================================
# Catalog and tool calls
# ============================================================================


@dataclass
class Catalog:
    upstream: dict[Platform, list[dict[str, Any]]]
    local: dict[str, LocalTool]

    def tools(self) -> list[dict[str, Any]]:
        return [*(t for tools in self.upstream.values() for t in tools), *(t.definition() for t in self.local.values())]

    def platform_of(self, name: str) -> Platform | None:
        return next((p for p, tools in self.upstream.items() if any(t.get("name") == name for t in tools)), None)


async def _none() -> None:
    return None


async def _connected(user_id: uuid.UUID | None) -> list[str]:
    """The user's connected platforms served by the connectors process, in registry order."""
    if user_id is None:
        return []
    async with sessionmaker()() as db:
        have = {c.platform for c in await usage.list_connections(db, user_id)}
    return [p for p in SPECS if p in have]


async def catalog(user_id: uuid.UUID | None = None) -> Catalog:
    """Tools come from the services when reachable; otherwise Meta and Google fall back to their built-in tool.
    The other platforms' tools are listed for the platforms this user has connected."""
    google_on = get_settings().enable_google
    others = await _connected(user_id)
    meta_tools, google_tools, *other_tools = await asyncio.gather(
        tools_client.list_tools("meta"),
        tools_client.list_tools("google") if google_on else _none(),
        *(connectors_client.list_tools(p) for p in others),
    )
    upstream: dict[Platform, list[dict[str, Any]]] = {}
    local: dict[str, LocalTool] = {}
    if meta_tools:
        upstream["meta"] = meta_tools
    else:
        local[META_CAMPAIGNS.name] = META_CAMPAIGNS
    if google_tools:
        upstream["google"] = google_tools
    elif google_on:
        local[GOOGLE_CAMPAIGNS.name] = GOOGLE_CAMPAIGNS
    for p, tools in zip(others, other_tools, strict=True):
        if tools:
            upstream[p] = tools
    return Catalog(upstream, local)


async def _run_local(ctx: McpContext, tool: LocalTool, args: dict[str, Any]) -> Outcome:
    try:
        parsed = tool.args.model_validate(args)
    except ValidationError as e:
        details = "; ".join(
            f"{'.'.join(str(p) for p in err['loc']) or 'arguments'}: {err['msg']}" for err in e.errors()
        )
        raise UserActionRequired(f"Invalid arguments: {details}") from e
    data = await tool.run(ctx, parsed)
    return Outcome(text_result(json.dumps(data, indent=2, default=str)))


async def _run_upstream(ctx: McpContext, platform: Platform, name: str, args: dict[str, Any]) -> Outcome:
    label = PLATFORM_LABEL[platform]
    conn = await _load_connection(ctx.user_id, platform)
    token = await (_meta_token(conn) if platform == "meta" else _google_refresh_token(conn))
    out = await tools_client.call_tool(platform, name, args, token)
    if out.reconnect:
        message = out.error or f"{label} token rejected"
        await _mark_reconnect(conn.id, message)
        return Outcome(
            text_result(f"{message}\nThe {label} connection needs to be reconnected at {_dashboard_url()}", True),
            message,
            out.upstream_calls,
            billable=False,  # the platform refused the login: no work done
        )
    if out.error or out.result is None:
        return Outcome(out.result, out.error, out.upstream_calls)
    return Outcome(await _only_enabled(ctx.user_id, platform, out.result), None, out.upstream_calls)


async def _only_enabled(user_id: uuid.UUID, platform: Platform, result: dict[str, Any]) -> dict[str, Any]:
    """The AI only ever sees the ad accounts the user enabled: list results drop the others."""
    async with sessionmaker()() as db:
        plan, _ = await plan_for(db, user_id)
        rows = await usage.accounts_for(db, user_id, plan)
    hidden = {r.id for r in rows if r.platform == platform and not r.enabled}
    s = "" if plan.accounts == 1 else "s"
    note = (
        "{n} more ad account(s) are connected but not enabled for AI access "
        f"(the {plan.name} plan allows {plan.accounts} account{s}). Only enabled accounts are shown. If the user "
        f"asks about another account, tell them to enable it at {_dashboard_url()}/accounts."
    )
    return hide_disabled_accounts(result, hidden, note)


async def _enabled_accounts(user_id: uuid.UUID, platform: str) -> list[str]:
    """The platform's accounts the user enabled for AI access (the connector refuses every other one)."""
    async with sessionmaker()() as db:
        plan, _ = await plan_for(db, user_id)
        rows = await usage.accounts_for(db, user_id, plan)
    return [r.id for r in rows if r.platform == platform and r.enabled]


async def _connector_token(conn: Connection, *, force: bool = False) -> str:
    async with sessionmaker()() as db:
        live = await db.get(Connection, conn.id)
        if live is None:
            raise UserActionRequired(f"{PLATFORM_LABEL[conn.platform]} is not connected any more.")
        try:
            token = await tokens.access_token(db, live, force=force)
        except ProviderError as e:
            if e.reconnect:
                await connections.mark_needs_reconnect(db, live.id, e.message)
                await db.commit()
                raise UserActionRequired(
                    f"{e.message}. The {PLATFORM_LABEL[conn.platform]} connection needs to be reconnected at "
                    f"{_dashboard_url()}"
                ) from e
            raise
        await db.commit()
        return token


async def _run_connector(ctx: McpContext, platform: str, tool: str, args: dict[str, Any]) -> Outcome:
    """A tool of a platform served by the connectors process, with the user's token and enabled accounts.
    A refused login is renewed once (when the platform can renew it) before the connection is marked."""
    label = PLATFORM_LABEL[platform]
    conn = await _load_connection(ctx.user_id, platform)
    allowed = await _enabled_accounts(ctx.user_id, platform)
    write = connectors_client.is_write(platform, tool)
    token = await _connector_token(conn)
    out = await connectors_client.call(
        platform, tool, args, tokens.headers(platform, token, allowed=allowed, write=write)
    )
    if out.reconnect and tokens.renewable(conn):
        token = await _connector_token(conn, force=True)
        out = await connectors_client.call(
            platform, tool, args, tokens.headers(platform, token, allowed=allowed, write=write)
        )
    if out.reconnect:
        message = out.error or f"{label} refused the login"
        await _mark_reconnect(conn.id, message)
        return Outcome(
            text_result(f"{message}\nThe {label} connection needs to be reconnected at {_dashboard_url()}", True),
            message,
            billable=False,  # the platform refused the login: no work done
        )
    return Outcome(out.result, out.error)


@dataclass(frozen=True)
class Route:
    """A tool resolved for this user: its platform and how to run it."""

    platform: str
    run: Callable[[], Awaitable[Outcome]]


def _route(ctx: McpContext, cat: Catalog, name: str, args: dict[str, Any]) -> Route | str:
    """Which platform serves `name` and how to run it; or why it can't run (a message for the model)."""
    local = cat.local.get(name)
    if local is not None:
        return Route(local.platform, lambda: _run_local(ctx, local, args))
    platform = cat.platform_of(name)
    if platform in ("meta", "google"):
        return Route(platform, lambda: _run_upstream(ctx, platform, name, args))
    found = connectors_client.resolve(name)
    if found is not None:
        other, tool = found
        return Route(other, lambda: _run_connector(ctx, other, tool, args))
    prefix = _platform_prefix(name)
    if prefix in SPECS:
        return (
            f"{PLATFORM_LABEL[prefix]} is not connected for this user (or its tools are temporarily unavailable). "
            f"Ask them to connect it at {_dashboard_url()}"
        )
    if prefix in ("meta", "google"):
        return "That tool is temporarily unavailable. Try again in a minute."
    return f"Unknown tool: {name[:200]}"


def _platform_prefix(name: str) -> str | None:
    if name.startswith("meta_"):
        return "meta"
    if name.startswith("google_ads_"):
        return "google"
    return next((p for p in SPECS if name.startswith(f"{p}_")), None)


async def call_tool(ctx: McpContext, name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Every tools/call ends here, and every one is metered (app/metering): a new platform or tool only needs to
    be resolvable by _route."""
    route = _route(ctx, await catalog(ctx.user_id), name, args)
    if isinstance(route, str):
        return metering.refused(ctx, ToolCall(name, _platform_prefix(name), args), route)
    return await metered(ctx, ToolCall(name, route.platform, args), route.run)


# ============================================================================
# JSON-RPC
# ============================================================================

PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL_ERROR = -32700, -32600, -32601, -32602, -32603


def rpc_error(code: int, message: str, msg_id: Any = None) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def negotiate_version(requested: Any) -> str:
    """The client's protocol version when we support it, otherwise our latest (the client then decides)."""
    return (
        requested
        if isinstance(requested, str) and requested in SUPPORTED_PROTOCOL_VERSIONS
        else LATEST_PROTOCOL_VERSION
    )


def _initialize(params: dict[str, Any]) -> dict[str, Any]:
    return {
        "protocolVersion": negotiate_version(params.get("protocolVersion")),
        "capabilities": {"tools": {"listChanged": False}},
        "serverInfo": SERVER_INFO,
        "instructions": INSTRUCTIONS,
    }


async def _tools_call(ctx: McpContext, params: dict[str, Any], msg_id: Any) -> dict[str, Any]:
    name = params.get("name")
    args = params.get("arguments") or {}
    if not isinstance(name, str) or not name or len(name) > 200:
        return rpc_error(INVALID_PARAMS, "params.name must be a tool name", msg_id)
    if not isinstance(args, dict):
        return rpc_error(INVALID_PARAMS, "params.arguments must be an object", msg_id)
    return {"jsonrpc": "2.0", "id": msg_id, "result": await call_tool(ctx, name, args)}


async def handle_message(ctx: McpContext, msg: Any) -> dict[str, Any] | None:
    """One JSON-RPC message → its response, or None for notifications and client responses."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return rpc_error(INVALID_REQUEST, "Invalid Request", msg.get("id") if isinstance(msg, dict) else None)
    method = msg.get("method")
    if method is None:
        return None  # a response to a server request; we never send any
    msg_id = msg.get("id")
    if not isinstance(method, str):
        return rpc_error(INVALID_REQUEST, "Invalid Request", msg_id)
    if "id" not in msg:
        return None  # notifications/initialized, notifications/cancelled, …
    params = msg.get("params") or {}
    if not isinstance(params, dict):
        return rpc_error(INVALID_PARAMS, "params must be an object", msg_id)
    try:
        if method == "initialize":
            return {"jsonrpc": "2.0", "id": msg_id, "result": _initialize(params)}
        if method == "ping":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": (await catalog(ctx.user_id)).tools()}}
        if method == "tools/call":
            return await _tools_call(ctx, params, msg_id)
    except Exception as e:  # noqa: BLE001
        log.exception("MCP %s failed (%s)", method, type(e).__name__)
        return rpc_error(INTERNAL_ERROR, "Internal error", msg_id)
    return rpc_error(METHOD_NOT_FOUND, f"Method not found: {method[:100]}", msg_id)
