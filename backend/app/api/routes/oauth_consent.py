"""MCP OAuth consent API for the frontend page `/oauth/consent?req=…` (`/api/v1/oauth/consent`)."""

from __future__ import annotations

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import db_session, require_user, user_router
from app.core.errors import Gone
from app.db.models import User
from app.mcp import oauth_provider
from app.schemas.oauth import ConsentIn, ConsentOut, ConsentRedirectOut

router = user_router("/oauth/consent", tags=["oauth"])

EXPIRED = "This request expired. Go back to your AI app and click Connect again."


@router.get("/{request_id}", response_model=ConsentOut)
async def get_consent(
    request_id: str, user: User = Depends(require_user), db: AsyncSession = Depends(db_session)
) -> ConsentOut:
    pending = await oauth_provider.load_pending(db, request_id)
    if pending is None:
        raise Gone(EXPIRED, code="request_expired")
    return ConsentOut(client_name=pending.client_name, redirect_host=pending.redirect_host, email=user.email)


@router.post("", response_model=ConsentRedirectOut)
async def decide(
    body: ConsentIn, user: User = Depends(require_user), db: AsyncSession = Depends(db_session)
) -> ConsentRedirectOut:
    """Approve or deny. The redirect goes to the client's registered redirect_uri (validated at /authorize)."""
    pending = await oauth_provider.load_pending(db, body.request_id)
    if pending is None:
        raise Gone("That connection request expired. Click Connect in your AI app again.", code="request_expired")
    return ConsentRedirectOut(redirect=await oauth_provider.complete_authorization(db, pending, user, body.approve))
