"""Billing (Dodo Payments) schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from app.schemas.dashboard import PlanSummary
from app.schemas.public import ApiModel


class SubscriptionOut(ApiModel):
    plan: str
    plan_name: str
    interval: str
    status: str
    provider: str
    current_period_start: datetime | None
    current_period_end: datetime | None
    cancel_at_period_end: bool
    one_time: bool
    comp: bool


class BillingOut(ApiModel):
    plan: PlanSummary
    subscription: SubscriptionOut | None
    ended: SubscriptionOut | None
    used: int
    ready: bool
    one_time: bool


class PlanChoice(ApiModel):
    plan: Literal["starter", "pro", "agency"]
    interval: Literal["month", "year"] = "month"


class UrlOut(ApiModel):
    url: str


class ChangeOut(ApiModel):
    url: str | None = None
    message: str | None = None


class SyncOut(ApiModel):
    subscription: SubscriptionOut | None
    message: str
