"""Admin API schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import Field, field_validator

from app.schemas.public import ApiModel

# ---------------- Overview ----------------


class Kpis(ApiModel):
    users: int = 0
    signups7: int = 0
    signups30: int = 0
    dau: int = 0
    wau: int = 0
    mau: int = 0
    connected_users: int = 0
    meta_users: int = 0
    google_users: int = 0
    needs_reconnect: int = 0
    expiring7: int = 0
    oauth_users: int = 0
    link_users: int = 0
    calls_today: int = 0
    calls7: int = 0
    calls30: int = 0
    errors30: int = 0
    blocked30: int = 0
    p95_7: int | None = None


class SeriesDay(ApiModel):
    day: str
    success: int
    error: int
    blocked: int
    users: int = 0


class SignupDay(ApiModel):
    day: str
    n: int


class TopUser(ApiModel):
    id: str
    email: str
    calls: int
    errors: int
    last_call: datetime | None


class TopTool(ApiModel):
    tool_name: str
    calls: int
    errors: int
    p95: int | None = None


class ClientCount(ApiModel):
    client: str
    calls: int
    oauth: int = 0
    link: int = 0


class RecentError(ApiModel):
    id: str
    email: str | None
    tool_name: str
    error_message: str | None
    created_at: datetime


class NearLimit(ApiModel):
    id: str
    email: str
    plan: str
    used: int
    limit: int
    pct: int


class OverviewOut(ApiModel):
    kpis: Kpis
    mrr: int
    paying: int
    comped: int
    past_due: int
    plan_counts: dict[str, int]
    series: list[SeriesDay]
    signups: list[SignupDay]
    top_users: list[TopUser]
    top_tools: list[TopTool]
    clients: list[ClientCount]
    errors: list[RecentError]
    near_limit: list[NearLimit]


# ---------------- Users ----------------


class UserConn(ApiModel):
    platform: str
    status: str
    name: str | None
    accounts: int


class AdminUserRow(ApiModel):
    id: str
    email: str
    created_at: datetime
    is_admin: bool
    is_super: bool
    suspended_at: datetime | None
    plan: str
    sub_status: str | None
    billing_interval: str | None
    sub_provider: str | None
    sub_end: datetime | None
    comp: bool
    conns: list[UserConn]
    calls_month: int
    calls_total: int
    errors_30: int
    last_call: datetime | None
    oauth_apps: int
    link_last_used: datetime | None
    limit: int
    pct: int


class UsersSummary(ApiModel):
    total: int
    paying: int
    connected: int
    active30: int
    reconnect: int


class UsersOut(ApiModel):
    rows: list[AdminUserRow]
    matched: int
    summary: UsersSummary


class DetailUser(ApiModel):
    id: str
    email: str
    name: str | None
    created_at: datetime
    is_admin: bool
    is_super: bool
    suspended_at: datetime | None
    suspended_reason: str | None
    email_verified_at: datetime | None


class DetailSub(ApiModel):
    id: str
    provider: str
    plan: str
    billing_interval: str
    status: str
    current_period_start: datetime | None
    current_period_end: datetime | None
    cancel_at_period_end: bool
    provider_subscription_id: str
    provider_customer_id: str | None
    reason: str | None
    granted_by: str | None
    created_at: datetime
    updated_at: datetime


class DetailConnection(ApiModel):
    id: str
    platform: str
    external_account_id: str | None
    external_account_name: str | None
    status: str
    last_error: str | None
    scopes: str | None
    token_expires_at: datetime | None
    created_at: datetime
    updated_at: datetime
    accounts: int
    synced_at: str | None


class DetailLink(ApiModel):
    id: str
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None


class DetailApp(ApiModel):
    client_name: str | None
    client_id: str
    first_at: datetime
    last_used_at: datetime | None
    active: bool


class ToolCount(ApiModel):
    tool_name: str
    calls: int
    errors: int


class AccountUse(ApiModel):
    account_id: str
    platform: str | None
    calls: int
    last_call: datetime


class RecentUserCall(ApiModel):
    id: str
    tool_name: str
    status: str
    duration_ms: int | None
    created_at: datetime
    error_message: str | None


class BillingEventRow(ApiModel):
    provider: str | None = None
    event_type: str
    event_id: str | None = None
    received_at: datetime
    processed: bool
    error: str | None
    email: str | None = None


class AuditRow(ApiModel):
    admin_email: str
    target_email: str | None = None
    target_user_id: str | None = None
    action: str
    details: dict[str, Any]
    created_at: datetime


class DetailTotals(ApiModel):
    total: int
    month: int
    errors30: int


class UserDetailOut(ApiModel):
    user: DetailUser
    plan: str
    comp: DetailSub | None
    subs: list[DetailSub]
    connections: list[DetailConnection]
    links: list[DetailLink]
    apps: list[DetailApp]
    daily: list[SeriesDay]
    tools: list[ToolCount]
    accounts: list[AccountUse]
    recent: list[RecentUserCall]
    events: list[BillingEventRow]
    audit: list[AuditRow]
    totals: DetailTotals
    clients: list[ClientCount]
    viewer_is_super: bool


# ---------------- Connections, usage, billing, apps, system ----------------


class AdminConnectionRow(ApiModel):
    id: str
    user_id: str
    email: str
    platform: str
    external_account_name: str | None
    status: str
    last_error: str | None
    token_expires_at: datetime | None
    created_at: datetime
    updated_at: datetime
    accounts: int
    enabled: int | None


class PlatformConnSummary(ApiModel):
    total: int
    needs_reconnect: int


class ConnectionsSummary(ApiModel):
    meta: PlatformConnSummary
    google: PlatformConnSummary
    expiring7: int


class ConnectionsOut(ApiModel):
    rows: list[AdminConnectionRow]
    summary: ConnectionsSummary


class UsageTool(ApiModel):
    tool_name: str
    platform: str | None
    calls: int
    users: int
    errors: int
    blocked: int
    avg_ms: int | None
    p95: int | None


class UsagePlatform(ApiModel):
    platform: str
    calls: int
    users: int
    errors: int


class HourCount(ApiModel):
    hour: int
    calls: int


class StatusCount(ApiModel):
    status: str
    calls: int


class UsageOut(ApiModel):
    days: int
    tools: list[UsageTool]
    platforms: list[UsagePlatform]
    hours: list[HourCount]
    clients: list[ClientCount]
    statuses: list[StatusCount]


class AdminSubRow(ApiModel):
    email: str
    user_id: str
    plan: str
    billing_interval: str
    status: str
    provider: str
    current_period_end: datetime | None
    cancel_at_period_end: bool
    provider_subscription_id: str
    provider_customer_id: str | None
    created_at: datetime
    updated_at: datetime


class PlanRevenue(ApiModel):
    plan: str
    subs: int
    mrr: int


class Churn(ApiModel):
    canceled30: int
    new30: int


class BillingAdminOut(ApiModel):
    subs: list[AdminSubRow]
    events: list[BillingEventRow]
    mrr: int
    by_plan: list[PlanRevenue]
    live: int
    comped: int
    churn: Churn


class AppRow(ApiModel):
    client_id: str
    client_name: str | None
    redirect: str | None
    created_at: datetime
    users: int
    active_tokens: int
    last_used: datetime | None
    calls30: int


class SystemCheck(ApiModel):
    name: str
    ok: bool
    detail: str


class DbInfo(ApiModel):
    size: str
    now: datetime


class TableRows(ApiModel):
    table: str
    rows: int


class MigrationRow(ApiModel):
    name: str
    applied_at: datetime


class SystemOut(ApiModel):
    checks: list[SystemCheck]
    db: DbInfo
    tables: list[TableRows]
    migrations: list[MigrationRow]
    audit: list[AuditRow]


# ---------------- Actions ----------------

ActionName = Literal[
    "comp_plan",
    "remove_comp",
    "suspend",
    "unsuspend",
    "sign_out",
    "revoke_ai_access",
    "revoke_app",
    "disconnect_platform",
    "make_admin",
    "remove_admin",
    "delete_user",
]


class ActionIn(ApiModel):
    action: ActionName
    plan: str | None = Field(default=None, max_length=20)
    months: str | None = Field(default=None, max_length=10)
    reason: str | None = Field(default=None, max_length=1000)
    client_id: str | None = Field(default=None, max_length=300)
    platform: str | None = Field(default=None, max_length=20)
    confirm: str | None = Field(default=None, max_length=320)

    @field_validator("months", mode="before")
    @classmethod
    def _months_text(cls, v: object) -> object:
        return str(v) if isinstance(v, int) else v


class MessageOut(ApiModel):
    message: str
