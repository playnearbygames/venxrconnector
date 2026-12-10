"""Schemas of the platform pages (GET /platforms, /platforms/{key}) and connecting by form."""

from __future__ import annotations

from pydantic import Field

from app.schemas.dashboard import AccountRowOut, PlatformOut
from app.schemas.public import ApiModel


class PlatformList(ApiModel):
    platforms: list[PlatformOut]
    kind_titles: dict[str, str]


class ToolOut(ApiModel):
    name: str  # as the AI sees it, e.g. linkedin_ads_run_report
    title: str
    summary: str  # the first sentence, for people
    description: str
    read_only: bool


class PlatformPlan(ApiModel):
    id: str
    name: str
    accounts: int  # how many accounts the plan allows, across every platform
    enabled: int  # how many are enabled now, across every platform
    calls: int  # tool calls the plan includes per month
    calls_used: int  # billable calls this month, across every platform


class PlatformDetail(PlatformOut):
    kind_title: str
    calls_this_month: int  # billable calls on this platform this month
    levels: dict[str, str]
    accounts: list[AccountRowOut]
    plan: PlatformPlan
    tools_available: bool  # false while the connectors process is starting or down
    tool_list: list[ToolOut]
    examples: list[str]
    message: str | None = None


class PlatformAccountsIn(ApiModel):
    enabled: list[str] = Field(default_factory=list, max_length=500)


class TokenIn(ApiModel):
    """A pasted API token, or (Shopify) the store's address and its app's client ID and secret."""

    token: str | None = Field(None, max_length=4000)
    shop: str | None = Field(None, max_length=300)
    client_id: str | None = Field(None, max_length=300)
    client_secret: str | None = Field(None, max_length=300)


class MessageOut(ApiModel):
    message: str
