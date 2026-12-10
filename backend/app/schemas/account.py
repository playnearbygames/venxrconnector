"""Request and response models for Account settings."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, Field

from app.schemas.auth import CamelModel, NewPassword, UserOut


class PasswordIn(BaseModel):
    current: Annotated[str, Field(max_length=200)] | None = None
    password: NewPassword


class IdentityOut(CamelModel):
    provider: str
    email: str | None
    created_at: datetime
    last_login_at: datetime | None


class ProviderOut(BaseModel):
    id: str
    label: str


class AccountOut(BaseModel):
    user: UserOut
    identities: list[IdentityOut]
    providers: list[ProviderOut]
    sessions: int


class RevokedOut(BaseModel):
    revoked: int
