"""Request and response models for the MCP OAuth consent page."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, Field

from app.schemas.auth import CamelModel

RequestId = Annotated[str, Field(min_length=1, max_length=200)]


class ConsentOut(CamelModel):
    client_name: str
    redirect_host: str
    email: str


class ConsentIn(CamelModel):
    request_id: RequestId
    approve: bool


class ConsentRedirectOut(BaseModel):
    redirect: str
