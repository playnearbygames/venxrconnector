"""The platforms served by backend/tools/connectors: the list, one platform's page, which of its accounts the
AI may use, and connecting by form (a pasted API token, or Shopify's store app keys).

Connecting by sign-in page, refreshing accounts and disconnecting are shared with Meta and Google:
`GET /connect/{key}` (routes/connections.py), `POST /connections/{key}/refresh`, `DELETE /connections/{key}`."""

from __future__ import annotations

from typing import Any

from fastapi import Depends, Path
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import db_session, require_user, user_router
from app.core.errors import AppError, NotFound
from app.db.models import User
from app.schemas.platforms import MessageOut, PlatformAccountsIn, PlatformDetail, PlatformList, TokenIn
from app.services.connections import ProviderError
from app.services.platforms import connect, views
from app.services.platforms.registry import FORM_PROVIDERS, KIND_TITLES, SPECS
from app.services.usage import list_connections

router = user_router(tags=["platforms"])

KeyPath = Path(pattern=r"^[a-z0-9_]{2,40}$")


@router.get("/platforms", response_model=PlatformList)
async def platforms(user: User = Depends(require_user), db: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    """Every platform, grouped by kind, with this user's connection to each."""
    by_platform = {c.platform: c for c in await list_connections(db, user.id)}
    return {"platforms": await views.platform_list(by_platform), "kind_titles": KIND_TITLES}


@router.get("/platforms/{key}", response_model=PlatformDetail)
async def platform(
    key: str = KeyPath, user: User = Depends(require_user), db: AsyncSession = Depends(db_session)
) -> dict[str, Any]:
    """One platform's page: connection, accounts and which the AI may use, its tools, questions to try."""
    return await views.detail(db, user.id, key)


@router.put("/platforms/{key}/accounts", response_model=PlatformDetail)
async def save_accounts(
    body: PlatformAccountsIn,
    key: str = KeyPath,
    user: User = Depends(require_user),
    db: AsyncSession = Depends(db_session),
) -> dict[str, Any]:
    """Which of this platform's accounts the AI may use (422 when over the plan's limit)."""
    return await views.save_accounts(db, user.id, key, [str(x).strip()[:300] for x in body.enabled])


@router.post("/platforms/{key}/token", response_model=MessageOut)
async def connect_by_form(
    body: TokenIn, key: str = KeyPath, user: User = Depends(require_user), db: AsyncSession = Depends(db_session)
) -> dict[str, str]:
    """Connects with a pasted API token, or Shopify with the store's app keys. The login is checked by listing
    its accounts before anything is stored."""
    sp = SPECS.get(key)
    if sp is None:
        raise NotFound("Not found.")
    if sp.provider not in FORM_PROVIDERS:
        raise AppError(f"{sp.name} connects with its sign-in page.", status_code=409, code="sign_in_page")
    try:
        if sp.provider == "shopify":
            message = await connect.connect_store(
                db, user.id, body.shop or "", body.client_id or "", body.client_secret or ""
            )
        else:
            message = await connect.connect_with_token(db, user.id, key, body.token or "")
    except ProviderError as e:
        raise AppError(e.message, status_code=422, code="connect_failed") from e
    return {"message": message}
