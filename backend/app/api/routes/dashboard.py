"""Dashboard API: overview, private MCP link, platform connections, OAuth apps, ad-account choice."""

from __future__ import annotations

from typing import Any

from fastapi import Depends, Path, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import db_session, require_user, user_router
from app.core.config import get_settings
from app.core.errors import AppError
from app.db.models import User
from app.schemas.dashboard import AccountsIn, AccountsOut, DashboardOut, PrivateLinkOut, RefreshOut
from app.services import dashboard as service
from app.services import oauth_apps
from app.services.platforms.registry import SPECS
from app.services.subscriptions import plan_for
from app.services.usage import accounts_for, list_connections, save_enabled_accounts

router = user_router(tags=["dashboard"])

PlatformPath = Path(pattern=r"^[a-z0-9_]{2,40}$")  # meta, google or a key of SPECS (check_platform says which)


@router.get("/dashboard", response_model=DashboardOut)
async def dashboard(user: User = Depends(require_user), db: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    """Everything the overview page shows."""
    return await service.overview(db, user)


@router.post("/mcp-link/regenerate", response_model=PrivateLinkOut)
async def regenerate_link(user: User = Depends(require_user), db: AsyncSession = Depends(db_session)) -> dict[str, str]:
    """Revokes the private link and creates a new one."""
    from app.services import mcp_links

    secret = await mcp_links.regenerate_secret(db, user.id)
    return {"private_link": mcp_links.private_link(secret)}


@router.post("/connections/{platform}/refresh", response_model=RefreshOut)
async def refresh_accounts(
    platform: str = PlatformPath, user: User = Depends(require_user), db: AsyncSession = Depends(db_session)
) -> dict[str, Any]:
    """Re-reads the accounts from the platform."""
    accounts = await service.refresh_accounts(db, user.id, service.check_platform(platform))
    sp = SPECS.get(platform)
    word = f"{sp.account_word[0].upper()}{sp.account_word[1:]}s" if sp else "Ad accounts"
    return {"accounts": accounts, "message": f"{word} refreshed: {len(accounts)} found"}


@router.delete("/connections/{platform}", status_code=204)
async def disconnect(
    platform: str = PlatformPath, user: User = Depends(require_user), db: AsyncSession = Depends(db_session)
) -> Response:
    """Disconnects a platform and deletes its stored tokens."""
    await service.disconnect(db, user.id, service.check_platform(platform, require_enabled=False))
    return Response(status_code=204)


@router.delete("/oauth-apps/{client_id}", status_code=204)
async def revoke_app(
    client_id: str = Path(min_length=1, max_length=300),
    user: User = Depends(require_user),
    db: AsyncSession = Depends(db_session),
) -> Response:
    """Revokes an AI app's access (it has to be connected again)."""
    await oauth_apps.revoke_app(db, user.id, client_id)
    return Response(status_code=204)


async def _accounts(db: AsyncSession, user: User, message: str | None = None) -> dict[str, Any]:
    plan, sub = await plan_for(db, user.id)
    conns = await list_connections(db, user.id)
    rows = await accounts_for(db, user.id, plan, conns)
    return {
        "plan": service.plan_summary(plan, sub),
        "rows": [r.as_dict() for r in rows],
        "meta_connected": any(c.platform == "meta" for c in conns),
        "google_connected": any(c.platform == "google" for c in conns),
        "google_enabled": get_settings().enable_google,
        "labels": {r.platform: service.PLATFORM_LABEL.get(r.platform, r.platform) for r in rows},
        "message": message,
    }


@router.get("/accounts", response_model=AccountsOut)
async def accounts(user: User = Depends(require_user), db: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    """Every ad account across the user's connections and which ones the AI may use."""
    return await _accounts(db, user)


@router.put("/accounts", response_model=AccountsOut)
async def save_accounts(
    body: AccountsIn, user: User = Depends(require_user), db: AsyncSession = Depends(db_session)
) -> dict[str, Any]:
    """Saves which ad accounts the AI may use (422 when more than the plan allows)."""
    plan, _ = await plan_for(db, user.id)
    chosen = body.ids()
    if len(chosen) > plan.accounts:
        s = "" if plan.accounts == 1 else "s"
        raise AppError(
            f"The {plan.name} plan allows {plan.accounts} ad account{s}. Upgrade for more.",
            status_code=422,
            code="over_limit",
        )
    await save_enabled_accounts(db, user.id, chosen)
    s = "" if len(chosen) == 1 else "s"
    return await _accounts(db, user, f"Saved: {len(chosen)} ad account{s} enabled")
