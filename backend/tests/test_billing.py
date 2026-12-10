"""Billing API with Dodo: overview, checkout (subscription and one-time modes), portal, plan change, sync."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.core.config import get_settings
from app.services import billing_dodo
from tests.test_dashboard import sql


class FakeDodo:
    """Stands in for the Dodo API: records requests, answers from `responses` by (method, path prefix)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Any]] = []
        self.responses: dict[tuple[str, str], Any] = {}

    async def __call__(self, method: str, path: str, body: Any = None) -> dict[str, Any]:
        self.calls.append((method, path, body))
        for (m, prefix), answer in self.responses.items():
            if m == method and path.startswith(prefix):
                if isinstance(answer, Exception):
                    raise answer
                return answer(path, body) if callable(answer) else answer
        raise AssertionError(f"unexpected Dodo call {method} {path}")


def configure(monkeypatch, *, one_time: bool = False) -> None:
    s = get_settings()
    values = {
        "dodo_api_key": "test-key",
        "dodo_webhook_secret": "whsec_c2VjcmV0LWtleS1mb3ItdGVzdHM=",
        "dodo_one_time_product_id": "pdt_once" if one_time else "",
    }
    for plan in ("starter", "pro", "agency"):
        for iv in ("month", "year"):
            values[f"dodo_product_{plan}_{iv}"] = f"pdt_{plan}_{iv}"
    for k, v in values.items():
        monkeypatch.setattr(s, k, v)


@pytest.fixture
def dodo(monkeypatch) -> FakeDodo:
    fake = FakeDodo()
    monkeypatch.setattr(billing_dodo, "dodo_api", fake)
    configure(monkeypatch)
    return fake


async def add_sub(
    user_id: uuid.UUID,
    provider: str = "dodo",
    plan: str = "pro",
    status: str = "active",
    end: datetime | None = None,
    customer: str | None = "cus_1",
    sub_id: str | None = None,
) -> str:
    sid = sub_id or f"sub_{uuid.uuid4().hex[:10]}"
    await sql(
        """insert into subscriptions(user_id, provider, provider_customer_id, provider_subscription_id, plan, status,
                                     current_period_end, cancel_at_period_end)
           values (:u, :p, :c, :s, :plan, :st, :end, :cancel)""",
        u=user_id,
        p=provider,
        c=customer,
        s=sid,
        plan=plan,
        st=status,
        end=end,
        cancel=provider == "dodo_once",
    )
    return sid


async def test_overview_free(user_client, dodo):
    c, _ = user_client
    d = (await c.get("/api/v1/billing")).json()
    assert d["plan"]["id"] == "free" and d["subscription"] is None and d["ended"] is None
    assert d["used"] == 0 and d["ready"] is True and d["oneTime"] is False


async def test_overview_ended_subscription(user_client, dodo):
    c, user = user_client
    await add_sub(user.id, status="canceled")
    d = (await c.get("/api/v1/billing")).json()
    assert d["subscription"] is None and d["ended"]["plan"] == "pro" and d["plan"]["id"] == "free"


async def test_checkout_subscription_mode(user_client, dodo):
    c, user = user_client
    dodo.responses[("POST", "/checkouts")] = {
        "checkout_url": "https://test.checkout.dodopayments.com/x",
        "session_id": "cks_1",
    }
    r = await c.post("/api/v1/billing/checkout", json={"plan": "pro", "interval": "year"})
    assert r.status_code == 200, r.text
    assert r.json() == {"url": "https://test.checkout.dodopayments.com/x"}
    _, path, body = dodo.calls[0]
    assert body["product_cart"] == [{"product_id": "pdt_pro_year", "quantity": 1}]
    assert body["customer"] == {"email": user.email}
    assert body["metadata"] == {"user_id": str(user.id), "plan": "pro", "interval": "year"}
    assert body["return_url"] == "http://testserver/dashboard/billing?checkout=success"


async def test_checkout_rules(user_client, dodo, monkeypatch):
    c, user = user_client
    assert (await c.post("/api/v1/billing/checkout", json={"plan": "free"})).status_code == 422
    await add_sub(user.id)
    r = await c.post("/api/v1/billing/checkout", json={"plan": "starter"})
    assert r.status_code == 409
    assert (
        r.json()["error"]["message"]
        == 'You already have a subscription. Use "Change plan" or "Manage billing" instead.'
    )
    monkeypatch.setattr(get_settings(), "dodo_api_key", "")
    r = await c.post("/api/v1/billing/checkout", json={"plan": "starter"})
    assert r.status_code == 400 and r.json()["error"]["message"] == "Checkout is not configured yet."


async def test_checkout_comp_user_can_buy(user_client, dodo):
    c, user = user_client
    await add_sub(user.id, provider="manual", customer=None, end=datetime.now(UTC) + timedelta(days=10))
    dodo.responses[("POST", "/checkouts")] = {"checkout_url": "https://pay/x"}
    assert (await c.post("/api/v1/billing/checkout", json={"plan": "starter"})).status_code == 200


async def test_checkout_one_time_mode(user_client, dodo, monkeypatch):
    configure(monkeypatch, one_time=True)
    c, user = user_client
    await add_sub(
        user.id, provider="dodo_once", plan="starter", end=datetime.now(UTC) + timedelta(days=5), customer="cus_once"
    )
    dodo.responses[("POST", "/checkouts")] = {
        "checkout_url": "https://pay/once",
        "session_id": f"cks_{uuid.uuid4().hex}",
    }
    r = await c.post("/api/v1/billing/checkout", json={"plan": "starter", "interval": "month"})
    assert r.status_code == 200 and r.json()["url"] == "https://pay/once"  # a one-time buyer can extend
    body = dodo.calls[0][2]
    assert body["product_cart"] == [{"product_id": "pdt_once", "quantity": 1, "amount": 2900}]
    assert body["customer"] == {"customer_id": "cus_once"}
    sid = dodo.responses[("POST", "/checkouts")]["session_id"]
    row = (
        await sql(
            "select payload, processed from billing_events where provider = 'dodo_checkout' and event_id = :s", s=sid
        )
    )[0]
    assert row["processed"] is True
    assert row["payload"] == {
        "user_id": str(user.id),
        "plan": "starter",
        "interval": "month",
        "amount": 2900,
        "currency": "USD",
    }
    assert (await c.get("/api/v1/billing")).json()["oneTime"] is True


async def test_checkout_provider_error(user_client, dodo):
    c, _ = user_client
    dodo.responses[("POST", "/checkouts")] = billing_dodo.DodoError("Dodo POST /checkouts: invalid product (HTTP 400)")
    r = await c.post("/api/v1/billing/checkout", json={"plan": "pro"})
    assert r.status_code == 502 and "invalid product" in r.json()["error"]["message"]


async def test_portal(user_client, dodo):
    c, user = user_client
    assert (await c.post("/api/v1/billing/portal")).status_code == 404
    await add_sub(user.id, provider="manual", customer=None)
    r = await c.post("/api/v1/billing/portal")
    assert r.status_code == 400 and "nothing to manage or pay" in r.json()["error"]["message"]
    await add_sub(user.id, customer="cus_42")
    dodo.responses[("POST", "/customers/cus_42/customer-portal/session")] = {"link": "https://portal/x"}
    r = await c.post("/api/v1/billing/portal")
    assert r.status_code == 200 and r.json() == {"url": "https://portal/x"}
    assert "return_url=http%3A%2F%2Ftestserver%2Fdashboard%2Fbilling" in dodo.calls[0][1]


def subscription_answer(product: str = "pdt_agency_month", status: str = "active", user_id: str | None = None):
    def answer(path: str, _body: Any) -> dict[str, Any]:
        return {
            "subscription_id": path.rsplit("/", 1)[1],
            "product_id": product,
            "status": status,
            "customer": {"customer_id": "cus_1", "email": "nobody@example.test"},
            "metadata": {"user_id": user_id} if user_id else {},
            "previous_billing_date": "2026-11-01T00:00:00Z",
            "next_billing_date": "2026-12-01T00:00:00Z",
            "cancel_at_next_billing_date": False,
        }

    return answer


async def test_change_plan_subscription(user_client, dodo):
    c, user = user_client
    sid = await add_sub(user.id, plan="pro")
    dodo.responses[("POST", f"/subscriptions/{sid}/change-plan")] = {}
    dodo.responses[("GET", f"/subscriptions/{sid}")] = subscription_answer()
    r = await c.post("/api/v1/billing/change", json={"plan": "agency", "interval": "month"})
    assert r.status_code == 200, r.text
    assert r.json() == {"url": None, "message": "Switched to Agency. The change is prorated."}
    assert dodo.calls[0][2] == {
        "product_id": "pdt_agency_month",
        "quantity": 1,
        "proration_billing_mode": "prorated_immediately",
    }
    assert (await c.get("/api/v1/billing")).json()["plan"]["id"] == "agency"


async def test_change_plan_one_time_gets_checkout(user_client, dodo, monkeypatch):
    configure(monkeypatch, one_time=True)
    c, user = user_client
    await add_sub(user.id, provider="dodo_once", plan="starter", end=datetime.now(UTC) + timedelta(days=5))
    dodo.responses[("POST", "/checkouts")] = {"checkout_url": "https://pay/up", "session_id": f"cks_{uuid.uuid4().hex}"}
    r = await c.post("/api/v1/billing/change", json={"plan": "pro"})
    assert r.status_code == 200 and r.json()["url"] == "https://pay/up"


async def test_sync(user_client, dodo):
    c, user = user_client
    r = await c.post("/api/v1/billing/sync")
    assert r.status_code == 200 and r.json()["subscription"] is None and "Payment received" in r.json()["message"]
    sid = await add_sub(user.id, plan="starter", status="pending")
    dodo.responses[("GET", f"/subscriptions/{sid}")] = subscription_answer("pdt_pro_year")
    r = await c.post("/api/v1/billing/sync")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["subscription"]["plan"] == "pro" and d["subscription"]["interval"] == "year"
    assert d["message"] == "You're on Pro. Thanks!"
