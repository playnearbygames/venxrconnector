"""Public JSON endpoints: site metadata, tool list, data-deletion status.

/meta and /tools are cached in-process for 60 seconds: every page view asks for them, and the tool lists come
from the tool services.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import Depends, Path
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import db_session, public_router
from app.core.config import Settings, get_settings
from app.core.database import fetch_one
from app.core.errors import NotFound
from app.mcp import connectors_client, tools_client
from app.schemas.public import DeletionStatus, SiteMeta, ToolList
from app.services import plans
from app.services.platforms.export import public_info
from app.services.platforms.registry import SPECS, configured

router = public_router(tags=["public"])

CACHE_SECONDS = 60.0
TOOL_COUNT_FLOOR = 170  # shown while the tool services are still starting
_cache: dict[str, tuple[float, Any]] = {}
_lock = asyncio.Lock()


def clear_cache() -> None:
    _cache.clear()


async def _cached(key: str, build: Callable[[], Awaitable[Any]]) -> Any:
    hit = _cache.get(key)
    if hit and hit[0] > time.monotonic():
        return hit[1]
    async with _lock:  # one rebuild at a time, the rest wait for it
        hit = _cache.get(key)
        if hit and hit[0] > time.monotonic():
            return hit[1]
        value = await build()
        _cache[key] = (time.monotonic() + CACHE_SECONDS, value)
        return value


def auth_providers(s: Settings) -> list[dict[str, str]]:
    """Social sign-in providers that have credentials configured."""
    enabled = {
        "google": (s.google_login_client_id and s.google_login_client_secret)
        or (s.google_client_id and s.google_client_secret),
        "github": s.github_client_id and s.github_client_secret,
        "microsoft": s.microsoft_client_id and s.microsoft_client_secret,
        "facebook": (s.facebook_login_app_id and s.facebook_login_app_secret) or (s.meta_app_id and s.meta_app_secret),
        "linkedin": s.linkedin_client_id and s.linkedin_client_secret,
    }
    labels = {
        "google": "Google",
        "github": "GitHub",
        "microsoft": "Microsoft",
        "facebook": "Facebook",
        "linkedin": "LinkedIn",
    }
    return [{"id": k, "label": labels[k]} for k, on in enabled.items() if on]


async def _build_meta() -> dict[str, Any]:
    s = get_settings()
    tools, others = await asyncio.gather(tools_client.tool_names(), connectors_client.tool_names())
    meta_n, google_n = len(tools["meta"]), len(tools["google"]) if s.enable_google else 0
    other_n = sum(len(v) for v in others.values())
    return {
        "brand": s.company_name,
        "public_url": s.public_url,
        "mcp_url": s.mcp_url,
        "support_email": s.support_email,
        "payment_processor": s.payment_processor,
        "google_enabled": s.enable_google,
        "tool_counts": {
            "meta": meta_n,
            "google": google_n,
            "connectors": other_n,
            "total": (meta_n + google_n + other_n) or TOOL_COUNT_FLOOR,
        },
        "platforms": [
            {**public_info(k), "tools": len(others.get(k, [])), "available": configured(k)[0]} for k in SPECS
        ],
        "plans": [p.as_dict() for p in plans.PLANS.values()],
        "billing": {"provider": "dodo", "ready": plans.billing_ready(), "one_time": plans.dodo_one_time()},
        "auth_providers": auth_providers(s),
    }


@router.get("/meta", response_model=SiteMeta)
async def site_meta() -> dict[str, Any]:
    """Brand, URLs, plans, tool counts and enabled sign-in providers."""
    return await _cached("meta", _build_meta)


@router.get("/tools", response_model=ToolList)
async def tools() -> dict[str, Any]:
    """Tool names per platform (empty when a tool service is off)."""
    return await _cached("tools", _tool_lists)


async def _tool_lists() -> dict[str, Any]:
    tools, others = await asyncio.gather(tools_client.tool_names(), connectors_client.tool_names())
    return {**tools, "others": others}


@router.get("/data-deletion/{code}", response_model=DeletionStatus)
async def deletion_status(
    code: str = Path(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$"),
    db: AsyncSession = Depends(db_session),
) -> dict[str, str]:
    """Status of a Meta data-deletion request (the URL Meta shows the person)."""
    row = await fetch_one(
        db, "select confirmation_code as code, status from deletion_requests where confirmation_code = :c", {"c": code}
    )
    if row is None:
        raise NotFound("No deletion request with that code.")
    return row
