"""Request dependencies: database session, current user, admin checks, safe redirect targets.

Every router is created through `public_router()`, `user_router()` or `admin_router()` below, so each
endpoint is rate-limited and protected by default; nothing is reachable without an explicit choice.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_session
from app.core.errors import NotFound, Unauthorized
from app.core.ratelimit import limit
from app.db.models import User


async def db_session() -> AsyncIterator[AsyncSession]:
    async for s in get_session():
        yield s


def current_user_optional(request: Request) -> User | None:
    return getattr(request.state, "user", None)


def require_user(request: Request) -> User:
    user = getattr(request.state, "user", None)
    if user is None:
        raise Unauthorized("Log in to continue.")
    return user


def is_super_admin(user: User) -> bool:
    return user.email.lower() in get_settings().admin_email_list


def is_admin(user: User) -> bool:
    return bool(user.is_admin) or is_super_admin(user)


def require_admin(request: Request) -> User:
    user = getattr(request.state, "user", None)
    # Hidden rather than forbidden: non-admins can't tell the admin API exists.
    if user is None or not is_admin(user):
        raise NotFound("Not found.")
    return user


def public_router(prefix: str = "", policy: str = "public", **kwargs) -> APIRouter:
    """Anyone may call these; rate-limited per IP."""
    return APIRouter(prefix=prefix, dependencies=[Depends(limit(policy, per="ip"))], **kwargs)


def user_router(prefix: str = "", policy: str = "api", **kwargs) -> APIRouter:
    """Signed-in users only; rate-limited per user."""
    return APIRouter(prefix=prefix, dependencies=[Depends(require_user), Depends(limit(policy, per="user"))], **kwargs)


def admin_router(prefix: str = "", **kwargs) -> APIRouter:
    """Admins only (404 for everyone else); rate-limited per admin."""
    return APIRouter(
        prefix=prefix, dependencies=[Depends(require_admin), Depends(limit("admin", per="user"))], **kwargs
    )


_SAFE_NEXT = re.compile(r"^/(?!/)[^\s\\]*$")


def safe_next(value: object, default: str = "/dashboard") -> str:
    """Only same-site relative paths, so `next` can never redirect off-site."""
    return value if isinstance(value, str) and _SAFE_NEXT.match(value) and len(value) < 500 else default
