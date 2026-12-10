"""One process that serves every platform connector in this folder (the venxr backend starts it on 127.0.0.1).

Each connector keeps its own MCP server, mounted at /<platform>/mcp, so a platform's tools, instructions and
account checks stay separate while they share one Python process instead of twenty. /healthz answers for all.

Run: MCP_INTERNAL_KEY=... CONNECTORS_PORT=8813 python host.py
"""

from __future__ import annotations

import contextlib
import importlib
import logging
import os
import sys
from pathlib import Path

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

# Every connector served here (folder name = platform key). tests/test_connectors.py checks none is left out.
PLATFORMS = (
    "dv360", "cm360", "sa360", "ga4", "search_console", "amazon_ads", "microsoft_ads", "linkedin_ads", "trade_desk",
    "snapchat_ads", "x_ads", "pinterest_ads", "doubleverify", "appsflyer", "adjust", "chatgpt_ads", "flipkart_ads",
    "shopify", "ahrefs", "adobe_analytics",
)
log = logging.getLogger("connectors.host")
logging.getLogger("mcp.server.streamable_http_manager").setLevel(logging.WARNING)  # one line per request otherwise


def connectors() -> dict:
    """platform -> its kit.Connector (importing each connector's server module)."""
    return {p: importlib.import_module(f"{p}.server").c for p in PLATFORMS}


def build_app() -> Starlette:
    conns = connectors()
    apps = {p: c.app() for p, c in conns.items()}   # creates each server's session manager

    @contextlib.asynccontextmanager
    async def lifespan(_: Starlette):
        async with contextlib.AsyncExitStack() as stack:
            for c in conns.values():
                await stack.enter_async_context(c.mcp.session_manager.run())
            yield

    async def healthz(_: Request) -> JSONResponse:
        return JSONResponse({"ok": True, "platforms": list(conns)})

    routes = [Route("/healthz", healthz), *(Mount(f"/{p}", app=a) for p, a in apps.items())]
    return Starlette(routes=routes, lifespan=lifespan)


def main() -> None:
    if not os.getenv("MCP_INTERNAL_KEY"):
        raise SystemExit("MCP_INTERNAL_KEY is not set.")
    uvicorn.run(build_app(), host=os.getenv("CONNECTORS_HOST", "127.0.0.1"),
                port=int(os.getenv("CONNECTORS_PORT", "8813")), log_level="warning")


if __name__ == "__main__":
    main()
