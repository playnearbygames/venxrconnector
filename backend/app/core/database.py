"""Async SQLAlchemy engine and the per-request session dependency."""

from __future__ import annotations

import ssl
from collections.abc import AsyncIterator, Mapping
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings

_engine: AsyncEngine | None = None
_sessionmaker: async_sessionmaker[AsyncSession] | None = None


def _connect_args() -> dict[str, Any]:
    settings = get_settings()
    args: dict[str, Any] = {
        # Supabase's pooler (pgbouncer, transaction mode) doesn't support prepared statements.
        "statement_cache_size": 0,
    }
    if settings.use_db_ssl:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE  # same as the previous `rejectUnauthorized: false`
        args["ssl"] = ctx
    else:
        args["ssl"] = False
    return args


def get_engine() -> AsyncEngine:
    global _engine, _sessionmaker
    if _engine is None:
        _engine = create_async_engine(
            get_settings().async_database_url,
            pool_size=10,
            max_overflow=5,
            pool_pre_ping=True,
            connect_args=_connect_args(),
        )
        _sessionmaker = async_sessionmaker(_engine, expire_on_commit=False)
    return _engine


def sessionmaker() -> async_sessionmaker[AsyncSession]:
    get_engine()
    assert _sessionmaker is not None
    return _sessionmaker


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency: one session per request, committed on success, rolled back on error."""
    async with sessionmaker()() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def dispose_engine() -> None:
    global _engine, _sessionmaker
    if _engine is not None:
        await _engine.dispose()
    _engine, _sessionmaker = None, None


# ---------------- Raw SQL helpers (analytics queries) ----------------


async def fetch_all(session: AsyncSession, sql: str, params: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    result = await session.execute(text(sql), dict(params or {}))
    return [dict(row) for row in result.mappings().all()]


async def fetch_one(session: AsyncSession, sql: str, params: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    result = await session.execute(text(sql), dict(params or {}))
    row = result.mappings().first()
    return dict(row) if row else None


async def execute(session: AsyncSession, sql: str, params: Mapping[str, Any] | None = None) -> int:
    result = await session.execute(text(sql), dict(params or {}))
    return result.rowcount or 0  # type: ignore[attr-defined]
