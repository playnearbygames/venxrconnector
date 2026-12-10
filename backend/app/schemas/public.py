"""Public API schemas (site metadata, tool list, data-deletion status) and the shared camelCase base model."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel


class ApiModel(BaseModel):
    """Base for API payloads: snake_case in Python, camelCase on the wire (both accepted on input).
    Numbers stored where text is expected (e.g. old ad-account statuses) are shown as text."""

    model_config = ConfigDict(
        alias_generator=to_camel, populate_by_name=True, from_attributes=True, coerce_numbers_to_str=True
    )


class PlanOut(ApiModel):
    id: str
    name: str
    tagline: str
    monthly: int
    yearly: int
    calls: int
    accounts: int
    features: list[str]
    highlight: bool


class ToolCounts(ApiModel):
    meta: int
    google: int
    connectors: int = 0  # every other platform together
    total: int


class PlatformInfo(ApiModel):
    key: str
    name: str
    kind: str
    kind_title: str
    about: str
    color: str
    short: str
    tools: int
    available: bool  # this server has its app keys: people can connect it now


class BillingInfo(ApiModel):
    provider: str = "dodo"
    ready: bool
    one_time: bool


class AuthProvider(ApiModel):
    id: str
    label: str


class SiteMeta(ApiModel):
    brand: str
    public_url: str
    mcp_url: str
    support_email: str
    payment_processor: str
    google_enabled: bool
    tool_counts: ToolCounts
    platforms: list[PlatformInfo] = []  # the platforms beyond Meta and Google Ads
    plans: list[PlanOut]
    billing: BillingInfo
    auth_providers: list[AuthProvider]


class ToolList(ApiModel):
    meta: list[str]
    google: list[str]
    others: dict[str, list[str]] = {}


class DeletionStatus(ApiModel):
    code: str
    status: str
