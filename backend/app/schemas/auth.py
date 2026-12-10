"""Request and response models for the email + password auth API."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel
from pydantic_core import PydanticCustomError

from app.api.deps import is_admin, is_super_admin
from app.db.models import User

MIN_PASSWORD = 8


def _check_new_password(value: str) -> str:
    if len(value) < MIN_PASSWORD:
        raise PydanticCustomError("password_too_short", "Use at least 8 characters for your password.")
    return value


Email = Annotated[str, Field(min_length=3, max_length=254)]
# Existing passwords are only bounded (so a login always answers "wrong email or password").
Password = Annotated[str, Field(min_length=1, max_length=200)]
# New passwords: 8 to 200 characters.
NewPassword = Annotated[str, Field(max_length=200), AfterValidator(_check_new_password)]
LinkToken = Annotated[str, Field(min_length=1, max_length=200)]


class CamelModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="ignore")


class SignupIn(BaseModel):
    email: Email
    password: NewPassword


class LoginIn(BaseModel):
    email: Email
    password: Password


class ForgotIn(BaseModel):
    email: Email


class ResetIn(BaseModel):
    token: LinkToken
    password: NewPassword


class VerifyIn(BaseModel):
    token: LinkToken


class ResetPeekOut(BaseModel):
    email: str


class UserOut(CamelModel):
    id: uuid.UUID
    email: str
    name: str | None
    avatar_url: str | None
    email_verified: bool
    has_password: bool
    is_admin: bool
    is_super_admin: bool
    created_at: datetime

    @classmethod
    def of(cls, user: User) -> UserOut:
        return cls(
            id=user.id,
            email=user.email,
            name=user.name,
            avatar_url=user.avatar_url,
            email_verified=user.email_verified_at is not None,
            has_password=bool(user.password_hash),
            is_admin=is_admin(user),
            is_super_admin=is_super_admin(user),
            created_at=user.created_at,
        )
