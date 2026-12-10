"""Plans and their limits (USD).

calls:    MCP tool calls per calendar month (UTC); blocked calls don't count.
accounts: ad accounts (Meta + Google) the AI may act on.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Literal

from app.core.config import get_settings

PlanId = Literal["free", "starter", "pro", "agency"]
Interval = Literal["month", "year"]
PAID_PLANS: tuple[PlanId, ...] = ("starter", "pro", "agency")


@dataclass(frozen=True)
class Plan:
    id: PlanId
    name: str
    tagline: str
    monthly: int
    yearly: int
    calls: int
    accounts: int
    log_retention_days: int
    features: tuple[str, ...] = field(default_factory=tuple)
    highlight: bool = False

    def as_dict(self) -> dict:
        d = asdict(self)
        d["features"] = list(self.features)
        return d


PLANS: dict[PlanId, Plan] = {
    "free": Plan(
        "free",
        "Free",
        "Try it with one ad account",
        0,
        0,
        50,
        1,
        7,
        (
            "50 tool calls / month",
            "1 ad account",
            "Meta Ads and Google Ads",
            "All read and write tools",
            "Call log (7 days)",
        ),
    ),
    "starter": Plan(
        "starter",
        "Starter",
        "For solo marketers and founders",
        29,
        290,
        1000,
        3,
        30,
        (
            "1,000 tool calls / month",
            "3 ad accounts",
            "Meta Ads and Google Ads",
            "Full call log and traces (30 days)",
            "Email support",
        ),
    ),
    "pro": Plan(
        "pro",
        "Pro",
        "For growth teams running real budgets",
        79,
        790,
        5000,
        10,
        90,
        (
            "5,000 tool calls / month",
            "10 ad accounts",
            "Everything in Starter",
            "Call log and traces (90 days)",
            "Priority email support",
        ),
        highlight=True,
    ),
    "agency": Plan(
        "agency",
        "Agency",
        "For agencies managing many clients",
        199,
        1990,
        25000,
        30,
        365,
        (
            "25,000 tool calls / month",
            "30 ad accounts",
            "Everything in Pro",
            "Call log and traces (1 year)",
            "Priority chat support",
        ),
    ),
}


def plan(plan_id: str | None) -> Plan:
    return PLANS.get(plan_id or "free", PLANS["free"])  # type: ignore[arg-type]


def price_cents(plan_id: PlanId, interval: Interval) -> int:
    p = PLANS[plan_id]
    return (p.yearly if interval == "year" else p.monthly) * 100


# ---------------- Dodo product mapping ----------------


def dodo_product_for(plan_id: PlanId, interval: Interval) -> str:
    return getattr(get_settings(), f"dodo_product_{plan_id}_{interval}", "") or ""


def plan_for_dodo_product(product_id: str) -> tuple[PlanId, Interval] | None:
    for p in PAID_PLANS:
        for iv in ("month", "year"):
            if product_id and dodo_product_for(p, iv) == product_id:  # type: ignore[arg-type]
                return p, iv  # type: ignore[return-value]
    return None


def dodo_one_time() -> bool:
    return bool(get_settings().dodo_one_time_product_id)


def billing_ready() -> bool:
    s = get_settings()
    products = s.dodo_one_time_product_id or all(dodo_product_for(p, "month") for p in PAID_PLANS)
    return bool(s.dodo_api_key and s.dodo_webhook_secret and products)
