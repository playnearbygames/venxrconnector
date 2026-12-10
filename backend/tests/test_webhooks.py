"""Dodo webhooks (Standard Webhooks signatures, idempotency, retries, one-time payments, refunds, subscription
events) and Meta's signed data-deletion callback."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import uuid
from datetime import timedelta
from urllib.parse import urlencode

import pytest

from app.core.config import get_settings
from app.services import billing_dodo
from tests.conftest import make_user
from tests.test_billing import FakeDodo, configure, subscription_answer
from tests.test_dashboard import add_connection, sql

KEY = b"secret-key-for-tests"  # matches configure(): whsec_ + base64(KEY)


def signed(body: dict, *, webhook_id: str | None = None, ts: int | None = None, key: bytes = KEY) -> dict:
    raw = json.dumps(body).encode()
    wid = webhook_id or f"msg_{uuid.uuid4().hex}"
    stamp = str(ts if ts is not None else int(time.time()))
    sig = base64.b64encode(hmac.new(key, f"{wid}.{stamp}.".encode() + raw, hashlib.sha256).digest()).decode()
    headers = {
        "webhook-id": wid,
        "webhook-timestamp": stamp,
        "webhook-signature": f"v1,{sig}",
        "content-type": "application/json",
    }
    return {"content": raw, "headers": headers}


@pytest.fixture
def dodo(monkeypatch) -> FakeDodo:
    fake = FakeDodo()
    monkeypatch.setattr(billing_dodo, "dodo_api", fake)
    configure(monkeypatch)
    return fake


async def event_row(webhook_id: str) -> dict:
    return (
        await sql("select processed, error from billing_events where provider = 'dodo' and event_id = :e", e=webhook_id)
    )[0]


async def test_bad_signatures(client, dodo):
    body = {"type": "subscription.active", "data": {"subscription_id": "sub_x"}}
    assert (await client.post("/webhooks/dodo", **signed(body, key=b"wrong"))).status_code == 401
    assert (await client.post("/webhooks/dodo", **signed(body, ts=int(time.time()) - 600))).status_code == 401
    req = signed(body)
    req["headers"].pop("webhook-signature")
    assert (await client.post("/webhooks/dodo", **req)).status_code == 401
    assert dodo.calls == []


async def test_subscription_event_and_duplicate(client, dodo):
    user = await make_user()
    sid = f"sub_{uuid.uuid4().hex[:10]}"
    dodo.responses[("GET", f"/subscriptions/{sid}")] = subscription_answer("pdt_pro_month", "active", str(user.id))
    req = signed({"type": "subscription.active", "data": {"subscription_id": sid}})
    r = await client.post("/webhooks/dodo", **req)
    assert r.status_code == 200 and r.json() == {"ok": True}
    row = (
        await sql(
            "select user_id, plan, billing_interval, status, provider from subscriptions "
            "where provider_subscription_id = :s",
            s=sid,
        )
    )[0]
    assert (row["user_id"], row["plan"], row["billing_interval"], row["status"], row["provider"]) == (
        user.id,
        "pro",
        "month",
        "active",
        "dodo",
    )
    assert (await event_row(req["headers"]["webhook-id"]))["processed"] is True

    r = await client.post("/webhooks/dodo", **req)  # same webhook-id again
    assert r.status_code == 200 and len(dodo.calls) == 1


@pytest.mark.parametrize(
    ("dodo_status", "ours"),
    [
        ("on_hold", "paused"),
        ("cancelled", "canceled"),
        ("expired", "canceled"),
        ("past_due", "past_due"),
        ("failed", "incomplete"),
    ],
)
async def test_subscription_status_mapping(client, dodo, dodo_status, ours):
    user = await make_user()
    sid = f"sub_{uuid.uuid4().hex[:10]}"
    dodo.responses[("GET", f"/subscriptions/{sid}")] = subscription_answer(
        "pdt_starter_year", dodo_status, str(user.id)
    )
    r = await client.post(
        "/webhooks/dodo", **signed({"type": "subscription.updated", "data": {"subscription_id": sid}})
    )
    assert r.status_code == 200
    assert (await sql("select status from subscriptions where provider_subscription_id = :s", s=sid))[0][
        "status"
    ] == ours


async def test_failure_is_retried(client, dodo):
    user = await make_user()
    sid = f"sub_{uuid.uuid4().hex[:10]}"
    dodo.responses[("GET", f"/subscriptions/{sid}")] = billing_dodo.DodoError(
        "Dodo GET /subscriptions: down (HTTP 503)"
    )
    req = signed({"type": "subscription.renewed", "data": {"subscription_id": sid}})
    r = await client.post("/webhooks/dodo", **req)
    assert r.status_code == 500
    row = await event_row(req["headers"]["webhook-id"])
    assert row["processed"] is False and "down" in row["error"]

    dodo.responses[("GET", f"/subscriptions/{sid}")] = subscription_answer("pdt_pro_month", "active", str(user.id))
    r = await client.post("/webhooks/dodo", **req)  # Dodo retries the same message
    assert r.status_code == 200
    assert await event_row(req["headers"]["webhook-id"]) == {"processed": True, "error": None}
    assert await sql("select 1 as x from subscriptions where provider_subscription_id = :s", s=sid) == [{"x": 1}]


async def test_invalid_json(client, dodo):
    req = signed({})
    req["content"] = b"not json"
    # re-sign the raw bytes
    wid, stamp = req["headers"]["webhook-id"], req["headers"]["webhook-timestamp"]
    sig = base64.b64encode(hmac.new(KEY, f"{wid}.{stamp}.not json".encode(), hashlib.sha256).digest()).decode()
    req["headers"]["webhook-signature"] = f"v1,{sig}"
    assert (await client.post("/webhooks/dodo", **req)).status_code == 400


def payment_answer(payment_id: str, session_id: str, amount: int = 2900, product: str = "pdt_once"):
    return {
        "payment_id": payment_id,
        "status": "succeeded",
        "product_cart": [{"product_id": product, "quantity": 1}],
        "checkout_session_id": session_id,
        "customer": {"customer_id": "cus_once", "email": "someone@example.test"},
        "currency": "USD",
        "total_amount": amount,
        "tax": 0,
        "metadata": {},
    }


async def _start_checkout(user_id: uuid.UUID, plan: str = "starter", interval: str = "month") -> str:
    session_id = f"cks_{uuid.uuid4().hex}"
    await sql(
        """insert into billing_events(provider, event_id, event_type, payload, processed)
           values ('dodo_checkout', :s, 'checkout.created', cast(:p as jsonb), true)""",
        s=session_id,
        p=json.dumps({"user_id": str(user_id), "plan": plan, "interval": interval, "amount": 2900}),
    )
    return session_id


async def test_one_time_payment_grants_then_extends_then_refund(client, dodo, monkeypatch):
    configure(monkeypatch, one_time=True)
    user = await make_user()

    async def pay() -> str:
        pid = f"pay_{uuid.uuid4().hex[:10]}"
        dodo.responses[("GET", f"/payments/{pid}")] = payment_answer(pid, await _start_checkout(user.id))
        r = await client.post("/webhooks/dodo", **signed({"type": "payment.succeeded", "data": {"payment_id": pid}}))
        assert r.status_code == 200, r.text
        return pid

    first = await pay()
    rows = await sql(
        """select provider_subscription_id as pid, plan, status, current_period_start as s,
                               current_period_end as e
             from subscriptions where user_id = :u and provider = 'dodo_once'""",
        u=user.id,
    )
    assert len(rows) == 1 and rows[0]["plan"] == "starter" and rows[0]["status"] == "active"
    first_end = rows[0]["e"]
    assert timedelta(days=27) < first_end - rows[0]["s"] < timedelta(days=32)

    second = await pay()  # buying the same plan again extends it
    row = (
        await sql(
            "select current_period_start as s, current_period_end as e from subscriptions "
            "where provider_subscription_id = :p",
            p=second,
        )
    )[0]
    assert row["s"] == first_end and row["e"] > first_end

    r = await client.post(
        "/webhooks/dodo", **signed({"type": "refund.succeeded", "data": {"payment_id": first, "is_partial": False}})
    )
    assert r.status_code == 200
    assert (await sql("select status from subscriptions where provider_subscription_id = :p", p=first))[0][
        "status"
    ] == "canceled"


async def test_one_time_underpayment_fails(client, dodo, monkeypatch):
    configure(monkeypatch, one_time=True)
    user = await make_user()
    pid = f"pay_{uuid.uuid4().hex[:10]}"
    dodo.responses[("GET", f"/payments/{pid}")] = payment_answer(pid, await _start_checkout(user.id), amount=100)
    r = await client.post("/webhooks/dodo", **signed({"type": "payment.succeeded", "data": {"payment_id": pid}}))
    assert r.status_code == 500
    assert await sql("select 1 from subscriptions where provider_subscription_id = :p", p=pid) == []


# ---------------- Meta data deletion ----------------


def meta_signed_request(payload: dict, secret: str) -> str:
    def b64(b: bytes) -> str:
        return base64.urlsafe_b64encode(b).decode().rstrip("=")

    body = b64(json.dumps(payload).encode())
    sig = b64(hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest())
    return f"{sig}.{body}"


async def test_meta_data_deletion(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "meta_app_secret", "meta-secret")
    user = await make_user()
    await add_connection(user.id)  # external_account_id 'fb-1'
    form = {
        "content": urlencode({"signed_request": meta_signed_request({"user_id": "fb-1"}, "meta-secret")}),
        "headers": {"content-type": "application/x-www-form-urlencoded"},
    }
    r = await client.post("/meta/data-deletion", **form)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["url"] == f"http://testserver/data-deletion?code={d['confirmation_code']}"
    assert await sql("select id from connections where user_id = :u", u=user.id) == []
    status = await client.get(f"/api/v1/data-deletion/{d['confirmation_code']}")
    assert status.json() == {"code": d["confirmation_code"], "status": "completed"}


async def test_meta_data_deletion_bad_signature(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "meta_app_secret", "meta-secret")
    bad = meta_signed_request({"user_id": "fb-1"}, "other-secret")
    r = await client.post(
        "/meta/data-deletion",
        content=urlencode({"signed_request": bad}),
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert r.status_code == 400
    r = await client.post(
        "/meta/data-deletion",
        content="signed_request=garbage",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert r.status_code == 400
