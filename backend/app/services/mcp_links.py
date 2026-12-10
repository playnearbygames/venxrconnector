"""Private MCP links: `{base_url}/mcp/vxr_…`. The database keeps sha256(secret) for lookup and an encrypted copy
so the dashboard can show the link again."""

from __future__ import annotations

import uuid

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.middleware import utcnow
from app.core.security import decrypt, encrypt, random_token, sha256_hex
from app.db.models import McpToken, User

SECRET_PREFIX = "vxr_"
REFRESH_PREFIX = "vxr_rt_"  # OAuth refresh tokens share the prefix and are never valid link secrets


def _new_secret() -> str:
    return f"{SECRET_PREFIX}{random_token(24)}"


def private_link(secret: str) -> str:
    return f"{get_settings().base_url}/mcp/{secret}"


def looks_like_secret(value: str | None) -> bool:
    return (
        bool(value) and value.startswith(SECRET_PREFIX) and not value.startswith(REFRESH_PREFIX) and len(value) <= 200
    )


async def get_or_create_secret(db: AsyncSession, user_id: uuid.UUID) -> str:
    """The user's active link secret, created on first use."""
    enc = (
        await db.execute(
            select(McpToken.token_enc)
            .where(McpToken.user_id == user_id, McpToken.revoked_at.is_(None))
            .order_by(McpToken.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if enc:
        return decrypt(enc)
    secret = _new_secret()
    db.add(McpToken(user_id=user_id, token_hash=sha256_hex(secret), token_enc=encrypt(secret)))
    await db.flush()
    return secret


async def regenerate_secret(db: AsyncSession, user_id: uuid.UUID) -> str:
    """Revokes every existing link of the user and issues a new one."""
    await db.execute(
        update(McpToken).where(McpToken.user_id == user_id, McpToken.revoked_at.is_(None)).values(revoked_at=utcnow())
    )
    return await get_or_create_secret(db, user_id)


async def resolve_secret(db: AsyncSession, secret: str) -> tuple[McpToken, User] | None:
    """The active link and its owner (suspended owners included; the caller decides)."""
    if not looks_like_secret(secret):
        return None
    row = (
        await db.execute(
            select(McpToken, User)
            .join(User, User.id == McpToken.user_id)
            .where(McpToken.token_hash == sha256_hex(secret), McpToken.revoked_at.is_(None))
        )
    ).first()
    return (row[0], row[1]) if row else None
