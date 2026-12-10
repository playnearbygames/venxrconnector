"""Dashboard, ad-account and activity (call log) schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import Field

from app.schemas.public import ApiModel

# ---------------- Overview ----------------


class AdAccount(ApiModel):
    id: str
    name: str | None = None
    currency: str | None = None
    status: str | None = None
    business: str | None = None


class ConnectionOut(ApiModel):
    platform: str
    status: str
    account_name: str | None
    accounts: list[AdAccount]
    token_expires_at: datetime | None
    last_error: str | None
    synced_at: str | None


class Connections(ApiModel):
    meta: ConnectionOut | None
    google: ConnectionOut | None


class PlanSummary(ApiModel):
    id: str
    name: str
    calls: int
    accounts: int
    subscription_status: str | None = None


class DailyCount(ApiModel):
    day: str
    calls: int


class RecentCall(ApiModel):
    id: str
    tool_name: str
    status: str
    duration_ms: int | None
    error_message: str | None
    client_user_agent: str | None
    created_at: datetime


class PlatformCalls(ApiModel):
    platform: str
    calls: int


class UsageSummary(ApiModel):
    this_month: int  # billable calls this month: what the plan's quota counts
    by_platform: list[PlatformCalls]  # the same calls, per platform
    enabled_accounts: int
    total: int
    last30: int
    errors30: int
    daily: list[DailyCount]
    recent: list[RecentCall]


class OAuthApp(ApiModel):
    client_id: str
    client_name: str | None
    created_at: datetime
    last_used_at: datetime | None


class ToolNames(ApiModel):
    meta: list[str]
    google: list[str]


class PlatformOut(ApiModel):
    """A platform served by backend/tools/connectors, as the overview and the platforms page list it."""

    key: str
    name: str
    kind: str
    about: str
    color: str
    short: str
    connect: str  # "oauth" (sign-in page) | "token" (pasted token) | "shopify" (store app keys)
    configured: bool
    not_configured_reason: str | None
    account_word: str
    token_label: str
    setup_hint: str
    tools: int
    connection: ConnectionOut | None


class DashboardOut(ApiModel):
    server_url: str
    private_link: str
    connections: Connections
    platforms: list[PlatformOut]
    plan: PlanSummary
    usage: UsageSummary
    oauth_apps: list[OAuthApp]
    tools: ToolNames
    google_enabled: bool
    meta_configured: bool
    google_configured: bool


class PrivateLinkOut(ApiModel):
    private_link: str


class RefreshOut(ApiModel):
    accounts: list[AdAccount]
    message: str


# ---------------- Ad accounts ----------------


class AccountRowOut(ApiModel):
    platform: str
    id: str
    name: str
    currency: str | None
    status: str | None
    business: str | None
    enabled: bool


class AccountsOut(ApiModel):
    plan: PlanSummary
    rows: list[AccountRowOut]
    meta_connected: bool
    google_connected: bool
    google_enabled: bool
    labels: dict[str, str]  # platform key -> its name, for every platform with a row
    message: str | None = None


class AccountsIn(ApiModel):
    enabled: list[str] = Field(default_factory=list, max_length=500)

    def ids(self) -> list[str]:
        """Distinct, trimmed IDs (each capped so a huge string can't be stored)."""
        out: list[str] = []
        for raw in self.enabled:
            value = str(raw).strip()[:300]  # site URLs and store addresses are longer than ad account ids
            if value and value not in out:
                out.append(value)
        return out


# ---------------- Activity ----------------


class CallRow(ApiModel):
    id: str
    user_email: str | None = None
    tool_name: str
    platform: str | None
    status: str
    duration_ms: int | None
    error_message: str | None
    account_id: str | None
    auth_kind: str | None
    oauth_client: str | None
    client_user_agent: str | None
    upstream_count: int
    created_at: datetime
    billable: bool  # counted toward the plan's monthly calls


class CallDetail(CallRow):
    arguments: Any = None
    response_body: Any = None
    upstream_calls: list[Any] | None = None
    response_bytes: int | None = None
    request_id: str | None = None


class PlatformCount(ApiModel):
    platform: str
    calls: int


class ToolStat(ApiModel):
    tool_name: str
    calls: int
    errors: int
    avg_ms: int | None


class CallStats(ApiModel):
    total: int
    errors: int
    blocked: int
    last24: int
    p50: int | None
    p95: int | None
    by_platform: list[PlatformCount]
    top_tools: list[ToolStat]


class ActivityOut(ApiModel):
    rows: list[CallRow]
    total: int
    page: int
    pages: int
    tools: list[str]
    retention_days: int
    stats: CallStats
