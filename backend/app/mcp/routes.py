"""HTTP routes for the MCP endpoint (/mcp, /mcp/{secret}) and its OAuth 2.1 authorization server.

    POST /mcp  + "Authorization: Bearer vxa_…"   OAuth access token (Claude / ChatGPT "Connect" button)
    POST /mcp/<vxr_secret>                        private link pasted into any MCP client
    POST /mcp  + "Authorization: Bearer vxr_…"   the same secret as an API token (n8n, scripts, Cursor)

Without credentials the answer is 401 + WWW-Authenticate pointing at the protected-resource metadata, which is
how OAuth-capable clients discover the login flow. Auth is never a cookie, so CORS is open on /mcp.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from mcp.server.auth.handlers.authorize import AuthorizationHandler
from mcp.server.auth.handlers.metadata import MetadataHandler, ProtectedResourceMetadataHandler
from mcp.server.auth.handlers.register import RegistrationHandler
from mcp.server.auth.handlers.token import TokenHandler
from mcp.server.auth.middleware.client_auth import AuthenticationError, ClientAuthenticator
from mcp.server.auth.routes import build_metadata, cors_middleware
from mcp.server.auth.settings import ClientRegistrationOptions, RevocationOptions
from mcp.shared.auth import ProtectedResourceMetadata
from mcp.shared.version import SUPPORTED_PROTOCOL_VERSIONS
from pydantic import AnyHttpUrl
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from app.core.config import get_settings
from app.core.database import sessionmaker
from app.core.ratelimit import POLICIES, client_ip, store
from app.mcp import gateway, oauth_provider
from app.metering import recorder

log = logging.getLogger("venxr.mcp")

CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "POST, GET, DELETE, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, Authorization, Mcp-Session-Id, Mcp-Protocol-Version, Last-Event-ID",
    "Access-Control-Expose-Headers": "Mcp-Session-Id, WWW-Authenticate",
    "Access-Control-Max-Age": "86400",
}


# ---------------- MCP endpoint ----------------


def _rpc_response(status: int, message: str, headers: dict[str, str] | None = None, code: int = -32000) -> JSONResponse:
    return JSONResponse(
        gateway.rpc_error(code, message), status_code=status, headers={**CORS_HEADERS, **(headers or {})}
    )


def _unauthorized(message: str, invalid: bool = False) -> JSONResponse:
    meta = oauth_provider.resource_metadata_url()
    safe = message.replace('"', "'")
    value = (
        f'Bearer error="invalid_token", error_description="{safe}", resource_metadata="{meta}"'
        if invalid
        else f'Bearer resource_metadata="{meta}"'
    )
    return _rpc_response(401, message, {"WWW-Authenticate": value})


def _auth_failure(problem: gateway.AuthProblem) -> JSONResponse:
    if problem == "missing":
        return _unauthorized("Sign in required. Connect this server from your AI client, or use your private link.")
    if problem == "invalid_link":
        return _rpc_response(401, "Invalid or revoked MCP link. Get a fresh one from your dashboard.")
    if problem == "suspended":
        return _rpc_response(403, f"This account is suspended. Contact {get_settings().support_email} for help.")
    return _unauthorized("The access token is invalid or expired.", invalid=True)


async def mcp_endpoint(request: Request) -> Response:
    if request.method == "OPTIONS":
        return Response(status_code=204, headers=CORS_HEADERS)
    if request.method != "POST":
        # Stateless server: no standalone SSE stream and no sessions to delete.
        return _rpc_response(405, "Method not allowed", {"Allow": "POST"})

    secret = request.path_params.get("secret")
    async with sessionmaker()() as db:
        auth = await gateway.authenticate(
            db, secret, request.headers.get("authorization"), request.headers.get("user-agent")
        )
    if isinstance(auth, str):
        return _auth_failure(auth)

    allowed, _, reset_in = store.hit("mcp", auth.rate_key, POLICIES["mcp"])
    if not allowed:
        return _rpc_response(
            429, f"Too many requests. Try again in {reset_in} seconds.", {"Retry-After": str(reset_in)}
        )

    version = request.headers.get("mcp-protocol-version")
    if version and version not in SUPPORTED_PROTOCOL_VERSIONS:
        supported = ", ".join(SUPPORTED_PROTOCOL_VERSIONS)
        return _rpc_response(400, f"Unsupported protocol version: {version[:40]} (supported: {supported})")

    try:
        payload: Any = json.loads(await request.body())
    except (ValueError, UnicodeDecodeError):
        return _rpc_response(400, "Parse error: the body must be JSON-RPC.", code=gateway.PARSE_ERROR)

    if isinstance(payload, list):
        if not payload or len(payload) > 50:
            return _rpc_response(400, "Invalid Request", code=gateway.INVALID_REQUEST)
        replies = [r for m in payload if (r := await gateway.handle_message(auth, m)) is not None]
        body: Any = replies or None
    else:
        body = await gateway.handle_message(auth, payload)
    if body is None:  # only notifications / responses
        return Response(status_code=202, headers=CORS_HEADERS)
    return JSONResponse(body, headers=CORS_HEADERS)


# ---------------- OAuth 2.1 authorization server ----------------

Handler = Callable[[Request], Awaitable[Response]]


def _limited(handler: Handler, policy: str = "oauth_server") -> Handler:
    """Per-IP rate limit in front of an SDK handler (these routes sit outside the FastAPI routers)."""

    async def endpoint(request: Request) -> Response:
        allowed, _, reset_in = store.hit(policy, f"ip:{client_ip(request)}", POLICIES[policy])
        if not allowed:
            return JSONResponse(
                {"error": "temporarily_unavailable", "error_description": "Too many requests. Try again shortly."},
                status_code=429,
                headers={"Retry-After": str(reset_in)},
            )
        return await handler(request)

    return endpoint


_NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}


def _revocation_handler(client_auth: ClientAuthenticator) -> Handler:
    """RFC 7009 revocation. (The SDK's handler wrongly requires a client_secret field even for public clients.)"""

    async def handle(request: Request) -> Response:
        try:
            client = await client_auth.authenticate_request(request)
        except AuthenticationError as e:
            return JSONResponse({"error": "unauthorized_client", "error_description": e.message}, 401, _NO_STORE)
        form = await request.form()
        value = form.get("token")
        if not isinstance(value, str) or not value or len(value) > 400:
            return JSONResponse({"error": "invalid_request", "error_description": "token is required"}, 400, _NO_STORE)
        provider = oauth_provider.provider
        found = await provider.load_access_token(value) or await provider.load_refresh_token(client, value)
        if found is not None and found.client_id == client.client_id:
            await provider.revoke_token(found)
        return Response(status_code=200, headers=_NO_STORE)  # unknown tokens: 200 too, per the RFC

    return handle


def _resource_metadata() -> ProtectedResourceMetadata:
    s = get_settings()
    return ProtectedResourceMetadata(
        resource=AnyHttpUrl(oauth_provider.mcp_resource_url()),
        authorization_servers=[AnyHttpUrl(s.base_url)],
        scopes_supported=[oauth_provider.MCP_SCOPE],
        resource_name=f"{s.company_name} Ads MCP",
        resource_documentation=AnyHttpUrl(f"{s.base_url}/docs"),
    )


def oauth_routes() -> list[Route]:
    """/.well-known/*, /register, /authorize, /token, /revoke (the MCP SDK's handlers over our provider)."""
    s = get_settings()
    provider = oauth_provider.provider
    registration = ClientRegistrationOptions(enabled=True, valid_scopes=None, default_scopes=[oauth_provider.MCP_SCOPE])
    revocation = RevocationOptions(enabled=True)
    metadata = build_metadata(AnyHttpUrl(s.base_url), AnyHttpUrl(f"{s.base_url}/docs"), registration, revocation)
    metadata.scopes_supported = [oauth_provider.MCP_SCOPE]
    client_auth = ClientAuthenticator(provider)
    resource = ProtectedResourceMetadataHandler(_resource_metadata()).handle
    get = ["GET", "OPTIONS"]
    post = ["POST", "OPTIONS"]
    return [
        Route(
            "/.well-known/oauth-authorization-server",
            cors_middleware(_limited(MetadataHandler(metadata).handle, "public"), get),
            methods=get,
        ),
        # RFC 9728 path for the /mcp resource, plus the root path some clients look for.
        Route(
            "/.well-known/oauth-protected-resource/mcp", cors_middleware(_limited(resource, "public"), get), methods=get
        ),
        Route("/.well-known/oauth-protected-resource", cors_middleware(_limited(resource, "public"), get), methods=get),
        Route("/authorize", _limited(AuthorizationHandler(provider).handle), methods=["GET", "POST"]),
        Route("/token", cors_middleware(_limited(TokenHandler(provider, client_auth).handle), post), methods=post),
        Route(
            "/register",
            cors_middleware(_limited(RegistrationHandler(provider, registration).handle), post),
            methods=post,
        ),
        Route("/revoke", cors_middleware(_limited(_revocation_handler(client_auth)), post), methods=post),
    ]


# ---------------- App wiring ----------------


def install(app: FastAPI) -> None:
    """Adds the MCP and OAuth routes to the app (before the frontend catch-all)."""
    methods = ["POST", "GET", "DELETE", "OPTIONS"]
    app.router.routes.append(Route("/mcp", mcp_endpoint, methods=methods))
    app.router.routes.append(Route("/mcp/{secret}", mcp_endpoint, methods=methods))
    app.router.routes.extend(oauth_routes())


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Starts the tool-call recorder (writing rows a previous run had to spill); flushes it on shutdown."""
    recorder.start()
    await recorder.replay_spilled()
    try:
        yield
    finally:
        await recorder.stop()
