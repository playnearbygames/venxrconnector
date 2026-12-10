"""Stored platform connections (Meta, Google Ads and every platform in services/platforms): encrypted tokens, the
account list, reconnect state, and what the UI may see of them."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.middleware import utcnow
from app.core.security import decrypt, encrypt
from app.db.models import Connection

Platform = str  # meta | google | a key of services.platforms.registry.SPECS


class ProviderError(Exception):
    """Error raised by an ad platform. `reconnect` = the stored credentials are no longer usable."""

    def __init__(self, message: str, reconnect: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.reconnect = reconnect


async def get_connection(db: AsyncSession, user_id: uuid.UUID, platform: str) -> Connection | None:
    return (
        await db.execute(select(Connection).where(Connection.user_id == user_id, Connection.platform == platform))
    ).scalar_one_or_none()


async def upsert_connection(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    platform: Platform,
    external_account_id: str | None,
    external_account_name: str | None,
    access_token: str,
    refresh_token: str | None = None,
    expires_at: datetime | None,
    scopes: str | None,
    metadata: dict[str, Any] | None = None,
) -> None:
    """Creates or replaces the user's connection for a platform. A reconnect keeps the old refresh token when the
    provider doesn't send a new one, and clears the reconnect flag."""
    stmt = insert(Connection).values(
        user_id=user_id,
        platform=platform,
        external_account_id=external_account_id,
        external_account_name=external_account_name,
        access_token_enc=encrypt(access_token),
        refresh_token_enc=encrypt(refresh_token) if refresh_token else None,
        token_expires_at=expires_at,
        scopes=scopes,
        metadata_=metadata or {},
    )
    ex = stmt.excluded
    stmt = stmt.on_conflict_do_update(
        index_elements=[Connection.user_id, Connection.platform],
        set_={
            "metadata": ex["metadata"],
            "external_account_id": ex.external_account_id,
            "external_account_name": ex.external_account_name,
            "access_token_enc": ex.access_token_enc,
            "refresh_token_enc": func.coalesce(ex.refresh_token_enc, Connection.refresh_token_enc),
            "token_expires_at": ex.token_expires_at,
            "scopes": ex.scopes,
            "status": "active",
            "last_error": None,
            "updated_at": func.now(),
        },
    )
    await db.execute(stmt)


async def update_access_token(
    db: AsyncSession, conn_id: uuid.UUID, access_token: str, expires_at: datetime | None
) -> None:
    await db.execute(
        update(Connection)
        .where(Connection.id == conn_id)
        .values(
            access_token_enc=encrypt(access_token),
            token_expires_at=expires_at,
            status="active",
            last_error=None,
            updated_at=func.now(),
        )
        .execution_options(synchronize_session=False)
    )


async def mark_needs_reconnect(db: AsyncSession, conn_id: uuid.UUID, error: str) -> None:
    """Flags the connection so the dashboard asks the user to reconnect it."""
    await db.execute(
        update(Connection)
        .where(Connection.id == conn_id)
        .values(status="needs_reconnect", last_error=(error or "")[:1000], updated_at=func.now())
        .execution_options(synchronize_session=False)
    )


async def delete_connection(db: AsyncSession, user_id: uuid.UUID, platform: str) -> None:
    await db.execute(delete(Connection).where(Connection.user_id == user_id, Connection.platform == platform))


async def google_access_token(db: AsyncSession, conn: Connection) -> str:
    """A valid Google access token for the connection, refreshing (and saving) it if it expires within a minute.
    Raises ProviderError(reconnect=True) when the refresh token is gone or rejected."""
    from app.services import google  # local import: google.py imports ProviderError from here

    if conn.token_expires_at and conn.token_expires_at - utcnow() > timedelta(seconds=60):
        return decrypt(conn.access_token_enc)
    if not conn.refresh_token_enc:
        raise ProviderError("No Google refresh token stored", True)
    access_token, expires_at = await google.refresh(decrypt(conn.refresh_token_enc))
    await update_access_token(db, conn.id, access_token, expires_at)
    conn.access_token_enc, conn.token_expires_at = encrypt(access_token), expires_at
    return access_token


def connection_payload(conn: Connection | None) -> dict[str, Any] | None:
    """What the UI may see about a connection: never tokens."""
    if conn is None:
        return None
    meta = conn.metadata_ or {}
    accounts = [
        {k: (str(a.get(k)) if a.get(k) is not None else None) for k in ("id", "name", "currency", "status", "business")}
        for a in meta.get("ad_accounts") or []
        if isinstance(a, dict)
    ]
    return {
        "platform": conn.platform,
        "status": conn.status,
        "account_name": conn.external_account_name,
        "accounts": accounts,
        "token_expires_at": conn.token_expires_at,
        "last_error": conn.last_error,
        "synced_at": meta.get("accounts_synced_at"),
    }
