"""FastAPI application factory."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from app.api.routes import (
    account,
    activity,
    admin,
    auth,
    billing,
    connections,
    dashboard,
    oauth_consent,
    platforms,
    public,
    social,
    webhooks,
)
from app.core.config import get_settings
from app.core.database import dispose_engine
from app.core.errors import error_body, install_error_handlers
from app.core.middleware import install_middleware
from app.core.ratelimit import install_rate_limit_handler
from app.db.migrate import migrate
from app.mcp import routes as mcp_routes
from app.mcp.tools_client import close_client as close_tools_client
from app.mcp.tools_process import start_tool_services, stop_tool_services
from app.services.billing_dodo import close_client as close_dodo_client
from app.services.platforms.signin import close_http as close_platforms_http

log = logging.getLogger("venxr")

API_PREFIX = "/api/v1"


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    if not settings.skip_migrations:
        applied = await migrate()
        log.info("migrations: %s", ", ".join(applied) if applied else "up to date")
    await start_tool_services()
    async with mcp_routes.lifespan(app):
        log.info("venxr listening on %s (MCP: %s)", settings.base_url, settings.mcp_url)
        yield
    await stop_tool_services()
    await close_tools_client()
    await close_dodo_client()
    await close_platforms_http()
    await dispose_engine()


def create_app() -> FastAPI:
    settings = get_settings()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    app = FastAPI(
        title=f"{settings.company_name} API",
        version="2.0.0",
        lifespan=lifespan,
        docs_url=None if settings.is_prod else "/api/docs",
        redoc_url=None,
        openapi_url=None if settings.is_prod else "/api/openapi.json",
    )
    install_error_handlers(app)
    install_rate_limit_handler(app)
    install_middleware(app)

    # JSON API
    for module in (public, auth, account, dashboard, platforms, activity, billing, admin, oauth_consent):
        app.include_router(module.router, prefix=API_PREFIX)
    # Browser redirect flows and server-to-server callbacks (no /api prefix)
    for module in (social, connections, webhooks):
        app.include_router(module.router)
    # MCP endpoint and its OAuth 2.1 authorization server
    mcp_routes.install(app)

    @app.get("/health", include_in_schema=False)
    async def health() -> dict:
        return {"ok": True}

    _mount_frontend(app, settings.frontend_dist)
    return app


def _mount_frontend(app: FastAPI, dist: Path) -> None:
    """Serves the built frontend: pre-rendered HTML for public pages, the SPA shell for everything else.

    The file list is read once at startup, so serving a page needs no filesystem lookups and request paths
    can never reach outside `dist` (only files in the index are ever returned).
    """
    if not dist.exists():
        log.warning("frontend not built (%s missing); run `npm run build` in frontend/", dist)
        return
    assets = dist / "assets"
    if assets.exists():
        app.mount("/assets", StaticFiles(directory=assets), name="assets")

    files = {p.relative_to(dist).as_posix(): p for p in dist.rglob("*") if p.is_file() and "assets" not in p.parts}
    shell = files.get("index.html")
    backend_prefixes = ("api/", "mcp", "auth/", "connect/", "webhooks/", ".well-known/", "oauth/meta", "oauth/google")

    @app.get("/{path:path}", include_in_schema=False)
    async def frontend(path: str) -> Response:
        if path.startswith(backend_prefixes):
            return JSONResponse(error_body("not_found", "Not found."), status_code=404)
        clean = path.strip("/")
        if clean in files:
            return FileResponse(files[clean], headers={"Cache-Control": "public, max-age=3600"})
        page = files.get(f"{clean}/index.html" if clean else "index.html")
        if page is not None and clean:  # pre-rendered public page
            return FileResponse(page, headers={"Cache-Control": "public, max-age=300"})
        if shell is None:
            return JSONResponse(error_body("not_found", "Not found."), status_code=404)
        return FileResponse(shell, headers={"Cache-Control": "no-cache"})


app = create_app()
