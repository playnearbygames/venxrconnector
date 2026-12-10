"""Browser sessions: opaque random cookie, sha256 stored in the database, with a small in-process cache.

The cache makes the per-request user lookup free for repeat requests. Entries live 15 seconds and are
dropped immediately on logout, password change, suspension and deletion (`forget_user`), so a revoked
session never outlives the request that revoked it on this instance.
"""

from __future__ import annotations

import time
import uuid
from datetime import timedelta

from sqlalchemy import delete, select

from app.core.database import sessionmaker
from app.core.middleware import utcnow
from app.core.security import random_token, sha256_hex
from app.db.models import Session, User

SESSION_DAYS = 30
_CACHE_TTL = 15.0
_cache: dict[str, tuple[float, User | None]] = {}


async def user_for_session(raw_token: str) -> User | None:
    key = sha256_hex(raw_token)
    hit = _cache.get(key)
    if hit and hit[0] > time.monotonic():
        return hit[1]
    async with sessionmaker()() as db:
        user = (
            await db.execute(
                select(User)
                .join(Session, Session.user_id == User.id)
                .where(Session.id_hash == key, Session.expires_at > utcnow(), User.suspended_at.is_(None))
            )
        ).scalar_one_or_none()
    if len(_cache) > 50_000:
        _cache.clear()
    _cache[key] = (time.monotonic() + _CACHE_TTL, user)
    return user


async def create_session(db, user_id: uuid.UUID) -> str:
    raw = random_token()
    db.add(Session(id_hash=sha256_hex(raw), user_id=user_id, expires_at=utcnow() + timedelta(days=SESSION_DAYS)))
    await db.flush()
    return raw


async def delete_session(db, raw_token: str) -> None:
    key = sha256_hex(raw_token)
    await db.execute(delete(Session).where(Session.id_hash == key))
    _cache.pop(key, None)


async def delete_user_sessions(db, user_id: uuid.UUID, *, keep_raw: str | None = None) -> int:
    """Signs a user out everywhere (optionally keeping the current browser). Returns how many were removed."""
    stmt = delete(Session).where(Session.user_id == user_id)
    if keep_raw:
        stmt = stmt.where(Session.id_hash != sha256_hex(keep_raw))
    result = await db.execute(stmt)
    forget_user(user_id)
    return result.rowcount or 0


def forget_user(user_id: uuid.UUID) -> None:
    """Drops cached sessions for a user (after logout-everywhere, suspension, deletion, role change)."""
    for key in [k for k, (_, u) in _cache.items() if u is not None and u.id == user_id]:
        _cache.pop(key, None)


def clear_cache() -> None:
    _cache.clear()


SESSION_MAX_AGE = SESSION_DAYS * 24 * 3600
