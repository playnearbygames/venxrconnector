"""AI apps a user connected through MCP OAuth: list them and revoke their access."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import execute, fetch_all


async def list_apps(db: AsyncSession, user_id: uuid.UUID) -> list[dict[str, Any]]:
    """Apps holding a live grant (not revoked, refresh token not expired), newest first."""
    return await fetch_all(
        db,
        """select t.client_id, c.info->>'client_name' as client_name, min(t.created_at) as created_at,
                  max(t.last_used_at) as last_used_at
             from oauth_tokens t join oauth_clients c on c.client_id = t.client_id
            where t.user_id = :uid and t.revoked_at is null and t.refresh_expires_at > now()
            group by t.client_id, c.info->>'client_name'
            order by max(t.created_at) desc""",
        {"uid": user_id},
    )


async def revoke_app(db: AsyncSession, user_id: uuid.UUID, client_id: str) -> int:
    """Revokes every live token the app holds for this user. Returns how many were revoked."""
    return await execute(
        db,
        "update oauth_tokens set revoked_at = now() where user_id = :uid and client_id = :cid and revoked_at is null",
        {"uid": user_id, "cid": client_id},
    )
