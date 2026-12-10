"""What a tool call is, shared by the gateway (which finds and runs tools) and app/metering (which counts and
logs every call): who is calling, what a run returns, and the refusals shown to the model."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Literal


@dataclass(frozen=True)
class McpContext:
    """Who is calling and through which credential."""

    user_id: uuid.UUID
    auth_kind: Literal["link", "oauth"]
    token_id: uuid.UUID | None  # mcp_tokens.id (private link / API token)
    oauth_token_id: uuid.UUID | None  # oauth_tokens.id
    oauth_client: str | None  # the OAuth client's registered name
    user_agent: str | None

    @property
    def rate_key(self) -> str:
        return f"link:{self.token_id}" if self.auth_kind == "link" else f"oauth:{self.oauth_token_id}"


@dataclass
class Outcome:
    """What running a tool produced. `error` is set when the platform (or the tool) reported a failure.
    `billable` is False when the platform did no work for it (it refused the login): see app/metering/meter.py."""

    result: dict[str, Any]
    error: str | None = None
    upstream_calls: list[Any] | None = None
    billable: bool = True


class UserActionRequired(Exception):
    """The user must do something (connect, reconnect, upgrade, enable an account) before the tool can run.
    Shown to the model as-is; the call is logged but not billed."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class Blocked(UserActionRequired):
    """A plan limit stopped the call: logged as "blocked", not billed."""


def text_result(text: str, is_error: bool = False) -> dict[str, Any]:
    result: dict[str, Any] = {"content": [{"type": "text", "text": text}]}
    if is_error:
        result["isError"] = True
    return result
