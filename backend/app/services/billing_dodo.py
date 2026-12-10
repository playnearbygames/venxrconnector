"""Dodo Payments (Merchant of Record).

Checkout is Dodo's hosted page: we create a checkout session server-side and send the user to its URL. Dodo
reports what happened through webhooks (/webhooks/dodo, Standard Webhooks signatures). Customers manage
cards, invoices and cancellation in Dodo's portal.

Two modes:
- subscription: one Dodo product per plan and interval (DODO_PRODUCT_*), renewed by Dodo.
- one-time ("pay what you want" product, DODO_ONE_TIME_PRODUCT_ID): the plan's price is charged once per
  month/year bought; the payment webhook grants a `dodo_once` period, buying the same plan again extends it.

API: https://docs.dodopayments.com/api-reference
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import time
import uuid
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import execute, fetch_one
from app.core.errors import AppError
from app.db.models import Subscription, User
from app.services import plans
from app.services.plans import PLANS, Interval, PlanId

log = logging.getLogger("venxr.dodo")

# Dodo status → ours. Access is granted for active / trialing / past_due (subscriptions.LIVE_STATUSES).
# past_due is Dodo's retry grace period; on_hold means renewal failed and retries stopped.
STATUS = {
    "active": "active",
    "past_due": "past_due",
    "on_hold": "paused",
    "paused": "paused",
    "pending": "incomplete",
    "failed": "incomplete",
    "cancelled": "canceled",
    "expired": "canceled",
}


class DodoError(AppError):
    """Dodo refused a request or answered something we can't use."""

    status_code, code = 502, "billing_error"


# ---------------- HTTP client ----------------

_client: httpx.AsyncClient | None = None


def api_base() -> str:
    return (
        "https://live.dodopayments.com" if get_settings().dodo_env == "live_mode" else "https://test.dodopayments.com"
    )


def client() -> httpx.AsyncClient:
    """One shared client (connection reuse) with bounded timeouts."""
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=5.0), limits=httpx.Limits(max_connections=20))
    return _client


async def close_client() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
    _client = None


async def dodo_api(method: str, path: str, body: Any = None) -> dict[str, Any]:
    """Calls the Dodo API. Errors carry Dodo's message, never our key."""
    headers = {"authorization": f"Bearer {get_settings().dodo_api_key}", "content-type": "application/json"}
    label = f"Dodo {method} {path.split('?')[0]}"
    try:
        res = await client().request(method, f"{api_base()}{path}", headers=headers, json=body)
    except httpx.HTTPError as err:
        raise DodoError(f"{label}: payment provider unreachable") from err
    try:
        data = res.json() if res.content else {}
    except ValueError:
        data = {}
    if res.status_code >= 400:
        detail = (data.get("message") or data.get("error") or data.get("code")) if isinstance(data, dict) else None
        raise DodoError(f"{label}: {detail or res.reason_phrase} (HTTP {res.status_code})")
    return data if isinstance(data, dict) else {}


# ---------------- Checkout ----------------


def _return_url() -> str:
    return f"{get_settings().base_url}/dashboard/billing?checkout=success"


async def _previous_customer(db: AsyncSession, user_id: uuid.UUID, providers: str) -> str | None:
    """Dodo customer from an earlier purchase, so saved details carry over. `providers` is a fixed LIKE pattern."""
    row = await fetch_one(
        db,
        """select provider_customer_id from subscriptions
            where user_id = :uid and provider like :p and provider_customer_id is not null
            order by updated_at desc limit 1""",
        {"uid": user_id, "p": providers},
    )
    return row["provider_customer_id"] if row else None


def _customer(customer_id: str | None, email: str) -> dict[str, str]:
    return {"customer_id": customer_id} if customer_id else {"email": email}


async def create_checkout(db: AsyncSession, user: User, plan: PlanId, interval: Interval) -> str:
    """Creates a hosted checkout for a plan and returns the URL to send the user to."""
    if plans.dodo_one_time():
        return await _create_one_time_checkout(db, user, plan, interval)
    product_id = plans.dodo_product_for(plan, interval)
    if not product_id:
        raise DodoError(
            f"No Dodo product configured for {plan} ({interval}). Set DODO_PRODUCT_{plan.upper()}_{interval.upper()}."
        )
    session = await dodo_api(
        "POST",
        "/checkouts",
        {
            "product_cart": [{"product_id": product_id, "quantity": 1}],
            "customer": _customer(await _previous_customer(db, user.id, "dodo"), user.email),
            "return_url": _return_url(),
            "metadata": {"user_id": str(user.id), "plan": plan, "interval": interval},
        },
    )
    if not session.get("checkout_url"):
        raise DodoError("Dodo did not return a checkout URL")
    return str(session["checkout_url"])


async def _create_one_time_checkout(db: AsyncSession, user: User, plan: PlanId, interval: Interval) -> str:
    """One-time purchase of a plan for 1 month / 1 year. We remember who started each checkout session
    (billing_events, provider 'dodo_checkout') so the payment webhook never depends on Dodo copying our
    metadata onto the payment."""
    amount = plans.price_cents(plan, interval)
    session = await dodo_api(
        "POST",
        "/checkouts",
        {
            "product_cart": [{"product_id": get_settings().dodo_one_time_product_id, "quantity": 1, "amount": amount}],
            "customer": _customer(await _previous_customer(db, user.id, "dodo%"), user.email),
            "return_url": _return_url(),
            "metadata": {"user_id": str(user.id), "plan": plan, "interval": interval},
        },
    )
    if not session.get("checkout_url") or not session.get("session_id"):
        raise DodoError("Dodo did not return a checkout URL")
    order = {"user_id": str(user.id), "plan": plan, "interval": interval, "amount": amount, "currency": "USD"}
    await execute(
        db,
        """insert into billing_events(provider, event_id, event_type, payload, processed)
           values ('dodo_checkout', :sid, 'checkout.created', cast(:payload as jsonb), true)
           on conflict (provider, event_id) do nothing""",
        {"sid": str(session["session_id"]), "payload": json.dumps(order)},
    )
    return str(session["checkout_url"])


# ---------------- Portal and plan changes ----------------


async def portal_url(sub: Subscription) -> str:
    """A one-time link to Dodo's customer portal (card, invoices, cancel)."""
    if not sub.provider_customer_id:
        raise DodoError("No Dodo customer on this subscription")
    return_url = quote(f"{get_settings().base_url}/dashboard/billing", safe="")
    data = await dodo_api(
        "POST", f"/customers/{quote(sub.provider_customer_id, safe='')}/customer-portal/session?return_url={return_url}"
    )
    if not data.get("link"):
        raise DodoError("Dodo did not return a portal link")
    return str(data["link"])


async def change_plan(db: AsyncSession, sub: Subscription, plan: PlanId, interval: Interval) -> None:
    """Moves an existing subscription to another plan/interval, prorated now."""
    product_id = plans.dodo_product_for(plan, interval)
    if not product_id:
        raise DodoError(f"No Dodo product configured for {plan} ({interval}).")
    await dodo_api(
        "POST",
        f"/subscriptions/{quote(sub.provider_subscription_id, safe='')}/change-plan",
        {"product_id": product_id, "quantity": 1, "proration_billing_mode": "prorated_immediately"},
    )
    # The subscription.plan_changed webhook updates our row too; sync now so the page shows it at once.
    try:
        await sync_subscription(db, sub.provider_subscription_id)
    except (DodoError, httpx.HTTPError) as err:
        log.warning("dodo sync after plan change failed: %s", err)


# ---------------- Webhook signature (Standard Webhooks) ----------------


def verify_webhook(
    raw: bytes, webhook_id: str | None, timestamp: str | None, signature: str | None, tolerance_seconds: int = 300
) -> bool:
    """HMAC-SHA256 over `{id}.{timestamp}.{body}` with the base64 key after "whsec_"; the signature header
    holds space-separated "v1,<base64 sig>" entries. Timestamps outside the tolerance are rejected."""
    secret = get_settings().dodo_webhook_secret
    if not secret or not webhook_id or not timestamp or not signature:
        return False
    try:
        ts = int(timestamp)
        key = base64.b64decode(secret.removeprefix("whsec_"))
    except ValueError:
        return False
    if abs(time.time() - ts) > tolerance_seconds:
        return False
    expected = hmac.new(key, f"{webhook_id}.{timestamp}.".encode() + raw, hashlib.sha256).digest()
    for part in signature.split(" "):
        version, _, sig = part.partition(",")
        if version != "v1" or not sig:
            continue
        try:
            given = base64.b64decode(sig, validate=True)
        except ValueError:
            continue
        if hmac.compare_digest(given, expected):
            return True
    return False


# ---------------- Webhook processing ----------------


async def handle_event(db: AsyncSession, webhook_id: str, evt: dict[str, Any]) -> bool:
    """Stores the event (idempotent on webhook-id) and applies it. Returns False for a duplicate of an event
    that was already processed; a previously failed event is processed again (Dodo's retry)."""
    event_type = str(evt.get("type") or "unknown")[:200]
    row = await fetch_one(
        db,
        """insert into billing_events(provider, event_id, event_type, payload)
           values ('dodo', :eid, :etype, cast(:payload as jsonb))
           on conflict (provider, event_id) do update set error = null
             where billing_events.processed = false
           returning id""",
        {"eid": webhook_id, "etype": event_type, "payload": json.dumps(evt)},
    )
    await db.commit()  # the event is on record even if processing fails
    if row is None:
        return False
    try:
        await _apply_event(db, event_type, evt.get("data") or {})
        await execute(db, "update billing_events set processed = true where id = :id", {"id": row["id"]})
        await db.commit()  # the change and the processed flag land together
    except Exception as err:
        await db.rollback()
        await execute(
            db, "update billing_events set error = :e where id = :id", {"id": row["id"], "e": str(err)[:1000]}
        )
        await db.commit()
        raise
    return True


async def _apply_event(db: AsyncSession, event_type: str, data: dict[str, Any]) -> None:
    sub_id = data.get("subscription_id")
    if event_type == "payment.succeeded" and data.get("payment_id") and not sub_id:
        await apply_one_time_payment(db, str(data["payment_id"]))
    elif event_type == "refund.succeeded" and data.get("payment_id") and data.get("is_partial") is not True:
        # A full refund of a one-time purchase ends that plan period.
        await execute(
            db,
            """update subscriptions set status = 'canceled', updated_at = now()
                where provider = 'dodo_once' and provider_subscription_id = :pid""",
            {"pid": str(data["payment_id"])},
        )
    elif sub_id and (event_type.startswith("subscription.") or data.get("payload_type") == "Subscription"):
        # Fetch the subscription instead of trusting the event body: always current, and out-of-order
        # deliveries can't roll the row back to an older state.
        await sync_subscription(db, str(sub_id), data)


async def _user_by_email(db: AsyncSession, email: str | None) -> str | None:
    if not email:
        return None
    row = await fetch_one(db, "select id::text as id from users where lower(email) = lower(:e)", {"e": email})
    return row["id"] if row else None


async def apply_one_time_payment(db: AsyncSession, payment_id: str) -> None:
    """Grants the plan bought by a successful one-time payment. Idempotent per payment."""
    p = await dodo_api("GET", f"/payments/{quote(payment_id, safe='')}")
    if p.get("status") != "succeeded":
        return
    product = get_settings().dodo_one_time_product_id
    if not any(isinstance(i, dict) and i.get("product_id") == product for i in p.get("product_cart") or []):
        return  # not a plan purchase

    # What was bought, and by whom: our own record of the checkout session first, then metadata.
    started = None
    if p.get("checkout_session_id"):
        started = await fetch_one(
            db,
            "select payload from billing_events where provider = 'dodo_checkout' and event_id = :sid",
            {"sid": str(p["checkout_session_id"])},
        )
    order = (started or {}).get("payload") or p.get("metadata") or {}
    plan = order.get("plan")
    interval: Interval = "year" if order.get("interval") == "year" else "month"
    if plan not in plans.PAID_PLANS:
        raise DodoError(f'Payment {payment_id}: unknown plan "{plan}"')
    customer = p.get("customer") or {}
    user_id = order.get("user_id") or await _user_by_email(db, customer.get("email"))
    if not user_id:
        raise DodoError(f"Payment {payment_id} could not be matched to a user")

    # In USD the amount before tax must cover the plan (Dodo enforces the session amount; this is a backstop).
    price = plans.price_cents(plan, interval)
    paid = int(p.get("total_amount") or 0) - int(p.get("tax") or 0)
    if p.get("currency") == "USD" and paid < price:
        raise DodoError(f"Payment {payment_id}: paid {paid} cents, {plan}/{interval} costs {price}")

    # Buying the same plan again extends it; a different plan starts now.
    current = await fetch_one(
        db,
        """select current_period_end from subscriptions
            where user_id = :uid and provider = 'dodo_once' and plan = :plan and status = 'active'
              and current_period_end > now()
            order by current_period_end desc limit 1""",
        {"uid": uuid.UUID(str(user_id)), "plan": plan},
    )
    start = current["current_period_end"] if current else datetime.now(UTC)
    await execute(
        db,
        """insert into subscriptions
             (user_id, provider, provider_customer_id, provider_subscription_id, plan, billing_interval, status,
              current_period_start, current_period_end, cancel_at_period_end, raw)
           values (:uid, 'dodo_once', :cust, :pid, :plan, :iv, 'active', cast(:start as timestamptz),
                   cast(:start as timestamptz) + make_interval(months => :months), true, cast(:raw as jsonb))
           on conflict (provider_subscription_id) do nothing""",
        {
            "uid": uuid.UUID(str(user_id)),
            "cust": customer.get("customer_id"),
            "pid": str(p.get("payment_id") or payment_id),
            "plan": plan,
            "iv": interval,
            "start": start,
            "months": 12 if interval == "year" else 1,
            "raw": json.dumps(p),
        },
    )


async def sync_subscription(db: AsyncSession, subscription_id: str, hint: dict[str, Any] | None = None) -> None:
    """Pulls a subscription from Dodo and upserts our row. `hint` (the webhook body) is only used to find the user."""
    s = await dodo_api("GET", f"/subscriptions/{quote(subscription_id, safe='')}")
    mapped = plans.plan_for_dodo_product(str(s.get("product_id") or ""))
    if not mapped:
        raise DodoError(f"Unknown Dodo product {s.get('product_id')}; set the DODO_PRODUCT_* env vars")
    plan, interval = mapped
    hint = hint or {}
    sid = str(s.get("subscription_id") or subscription_id)

    # Who is this? Our checkout metadata, then a row we already have, then the customer's email.
    user_id = (s.get("metadata") or {}).get("user_id") or (hint.get("metadata") or {}).get("user_id")
    if not user_id:
        known = await fetch_one(
            db, "select user_id::text as id from subscriptions where provider_subscription_id = :sid", {"sid": sid}
        )
        user_id = known["id"] if known else None
    customer = s.get("customer") or {}
    if not user_id:
        user_id = await _user_by_email(db, customer.get("email") or (hint.get("customer") or {}).get("email"))
    if not user_id:
        raise DodoError(f"Dodo subscription {sid} could not be matched to a user")

    await execute(
        db,
        """insert into subscriptions
             (user_id, provider, provider_customer_id, provider_subscription_id, plan, billing_interval, status,
              current_period_start, current_period_end, cancel_at_period_end, raw)
           values (:uid, 'dodo', :cust, :sid, :plan, :iv, :status, :start, :end, :cancel, cast(:raw as jsonb))
           on conflict (provider_subscription_id) do update set
             provider_customer_id = excluded.provider_customer_id, plan = excluded.plan,
             billing_interval = excluded.billing_interval, status = excluded.status,
             current_period_start = excluded.current_period_start, current_period_end = excluded.current_period_end,
             cancel_at_period_end = excluded.cancel_at_period_end, raw = excluded.raw, updated_at = now()""",
        {
            "uid": uuid.UUID(str(user_id)),
            "cust": customer.get("customer_id"),
            "sid": sid,
            "plan": plan,
            "iv": interval,
            "status": STATUS.get(str(s.get("status")), str(s.get("status"))),
            "start": _ts(s.get("previous_billing_date")),
            "end": _ts(s.get("next_billing_date")),
            "cancel": bool(s.get("cancel_at_next_billing_date")),
            "raw": json.dumps(s),
        },
    )


def _ts(value: Any) -> datetime | None:
    """Dodo ISO timestamps → aware datetimes (asyncpg wants datetime objects, not strings)."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def plan_name(plan_id: str) -> str:
    p = PLANS.get(plan_id)  # type: ignore[call-overload]
    return p.name if p else plan_id


# ---------------- Account billing (what the /billing API does) ----------------


def subscription_payload(sub: Subscription | None) -> dict[str, Any] | None:
    """A subscription as the UI shows it (no provider IDs)."""
    if sub is None:
        return None
    return {
        "plan": sub.plan,
        "plan_name": plan_name(sub.plan),
        "interval": sub.billing_interval,
        "status": sub.status,
        "provider": sub.provider,
        "current_period_start": sub.current_period_start,
        "current_period_end": sub.current_period_end,
        "cancel_at_period_end": sub.cancel_at_period_end,
        "one_time": sub.provider == "dodo_once",
        "comp": sub.provider == "manual",
    }


def is_over(sub: Subscription) -> bool:
    """A cancelled subscription, or a one-time / comp period past its end date, no longer grants a plan."""
    if sub.status == "canceled":
        return True
    end = sub.current_period_end
    return sub.provider in ("dodo_once", "manual") and end is not None and end <= datetime.now(UTC)


async def billing_overview(db: AsyncSession, user: User) -> dict[str, Any]:
    """Current plan, the latest subscription (or the one that ended), this month's usage."""
    from app.services.dashboard import plan_summary
    from app.services.subscriptions import latest_subscription, plan_for
    from app.services.usage import calls_this_month

    plan, _ = await plan_for(db, user.id)
    latest = await latest_subscription(db, user.id)
    used = await calls_this_month(db, user.id)
    over = latest is not None and is_over(latest)
    return {
        "plan": plan_summary(plan),
        "subscription": None if over else subscription_payload(latest),
        "ended": subscription_payload(latest) if over else None,
        "used": used,
        "ready": plans.billing_ready(),
        "one_time": plans.dodo_one_time(),
    }


async def start_checkout(db: AsyncSession, user: User, plan: PlanId, interval: Interval) -> str:
    """Checkout rules: a paying subscriber can't start a second subscription (plan changes go through
    change/portal); comp plans and one-time passes can buy (one-time purchases extend or switch)."""
    from app.services.subscriptions import active_subscription

    if not plans.billing_ready():
        raise AppError("Checkout is not configured yet.", code="billing_not_ready")
    current = await active_subscription(db, user.id)
    if current is not None and (
        current.provider in ("revenuecat", "paddle") or (current.provider == "dodo" and not plans.dodo_one_time())
    ):
        raise AppError(
            'You already have a subscription. Use "Change plan" or "Manage billing" instead.',
            status_code=409,
            code="already_subscribed",
        )
    return await create_checkout(db, user, plan, interval)


async def open_portal(db: AsyncSession, user: User) -> str:
    """Dodo's customer portal for the user's latest subscription."""
    from app.services.subscriptions import latest_subscription

    sub = await latest_subscription(db, user.id)
    if sub is None:
        raise AppError(
            "You don't have a subscription yet. Pick a plan on the pricing page.",
            status_code=404,
            code="no_subscription",
        )
    if sub.provider == "manual":
        raise AppError(
            f"Your plan was granted by the {get_settings().company_name} team, so there is nothing to manage or pay.",
            code="comp_plan",
        )
    if sub.provider not in ("dodo", "dodo_once"):
        raise AppError("No billing portal is available for this subscription yet. Contact support.", code="no_portal")
    return await portal_url(sub)


async def change(db: AsyncSession, user: User, plan: PlanId, interval: Interval) -> dict[str, Any]:
    """Switches a Dodo subscription in place (prorated). Comp plans, one-time passes, one-time mode and users
    without a plan get a checkout URL instead."""
    from app.services.subscriptions import active_subscription

    sub = await active_subscription(db, user.id)
    if sub is not None and sub.provider == "dodo" and not plans.dodo_one_time():
        await change_plan(db, sub, plan, interval)
        return {"message": f"Switched to {PLANS[plan].name}. The change is prorated."}
    if sub is not None and sub.provider not in ("manual", "dodo_once", "dodo"):
        raise AppError('Use "Manage billing" to change your plan.', code="no_change")
    return {"url": await start_checkout(db, user, plan, interval)}


async def sync(db: AsyncSession, user: User) -> dict[str, Any]:
    """After returning from checkout: refreshes a Dodo subscription from the API (webhooks may lag)."""
    from app.services.subscriptions import latest_subscription

    sub = await latest_subscription(db, user.id)
    if sub is not None and sub.provider == "dodo" and plans.billing_ready():
        try:
            await sync_subscription(db, sub.provider_subscription_id)
            await db.flush()
            db.expire(sub)
            sub = await latest_subscription(db, user.id)
        except DodoError as err:
            log.warning("dodo sync failed: %s", err)
    if sub is not None and not is_over(sub):
        return {"subscription": subscription_payload(sub), "message": f"You're on {plan_name(sub.plan)}. Thanks!"}
    return {
        "subscription": None,
        "message": "Payment received. Your plan updates as soon as the payment is confirmed (usually a few seconds); "
        "refresh this page.",
    }
