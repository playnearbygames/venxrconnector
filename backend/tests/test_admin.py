"""Admin read API: hidden from non-admins, every page answers with data, MRR excludes comp plans."""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.core.database import sessionmaker
from app.db.models import User
from app.mcp import tools_client
from app.services import sessions
from app.services.admin import summarize_plan_mix
from tests.conftest import CSRF, make_user
from tests.test_billing import add_sub
from tests.test_dashboard import add_call, add_connection, add_oauth_app

ADMIN_PAGES = ["overview", "users", "connections", "usage", "calls", "billing", "apps", "system"]


@asynccontextmanager
async def signed_in(app, user: User, ip: str = "127.0.0.9"):
    async with sessionmaker()() as db:
        raw = await sessions.create_session(db, user.id)
        await db.commit()
    transport = httpx.ASGITransport(app=app, client=(ip, 50000))
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver", headers=CSRF, cookies={"sid": raw}
    ) as c:
        yield c


@pytest.fixture(autouse=True)
def _tools(monkeypatch):
    async def list_tools(platform):
        return [{"name": f"{platform}_tool"}] if platform == "meta" else None

    async def names():
        return {"meta": ["meta_tool"], "google": []}

    monkeypatch.setattr(tools_client, "list_tools", list_tools)
    monkeypatch.setattr(tools_client, "tool_names", names)


async def test_hidden_from_non_admins(user_client, client):
    c, user = user_client
    for page in ADMIN_PAGES:
        assert (await c.get(f"/api/v1/admin/{page}")).status_code == 404, page
        assert (await client.get(f"/api/v1/admin/{page}")).status_code == 404, page
    assert (await c.get(f"/api/v1/admin/users/{user.id}")).status_code == 404
    r = await c.post(f"/api/v1/admin/users/{user.id}/actions", json={"action": "sign_out"})
    assert r.status_code == 404


async def test_pages_answer(admin_client):
    c, _ = admin_client
    target = await make_user()
    await add_connection(target.id)
    await add_call(target.id, status="error", error="Boom")
    await add_oauth_app(target.id)
    for page in ADMIN_PAGES:
        r = await c.get(f"/api/v1/admin/{page}")
        assert r.status_code == 200, (page, r.text)

    o = (await c.get("/api/v1/admin/overview")).json()
    assert o["kpis"]["users"] >= 1 and len(o["series"]) == 30 and len(o["signups"]) == 30
    assert any(e["email"] == target.email for e in o["errors"])

    u = (await c.get("/api/v1/admin/users", params={"q": target.email})).json()
    assert u["matched"] == 1 and u["rows"][0]["conns"][0]["platform"] == "meta" and u["rows"][0]["plan"] == "free"
    assert u["summary"]["total"] >= 1
    assert (await c.get("/api/v1/admin/users", params={"q": target.email, "platform": "none"})).json()["matched"] == 0
    assert (await c.get("/api/v1/admin/users", params={"q": target.email, "state": "active"})).json()["matched"] == 1
    assert (await c.get("/api/v1/admin/users", params={"sort": "calls"})).status_code == 200

    d = (await c.get(f"/api/v1/admin/users/{target.id}")).json()
    assert d["user"]["email"] == target.email and d["totals"]["total"] == 1 and len(d["daily"]) == 30
    assert d["connections"][0]["accounts"] == 2 and d["apps"][0]["active"] is True and d["viewerIsSuper"] is True
    assert (await c.get(f"/api/v1/admin/users/{uuid.uuid4()}")).status_code == 404
    assert (await c.get("/api/v1/admin/users/not-a-uuid")).status_code == 404

    conns = (await c.get("/api/v1/admin/connections", params={"platform": "meta"})).json()
    assert any(r["email"] == target.email for r in conns["rows"]) and conns["summary"]["meta"]["total"] >= 1
    expiring = (await c.get("/api/v1/admin/connections", params={"status": "expiring"})).json()["rows"]
    assert all(r["email"] != target.email for r in expiring)  # its token lasts 50 more days

    usage = (await c.get("/api/v1/admin/usage", params={"days": 7})).json()
    assert usage["days"] == 7 and len(usage["hours"]) == 24
    assert (await c.get("/api/v1/admin/usage", params={"days": 13})).json()["days"] == 30

    calls = (await c.get("/api/v1/admin/calls", params={"q": target.email})).json()
    assert calls["total"] == 1 and calls["rows"][0]["userEmail"] == target.email
    detail = await c.get(f"/api/v1/admin/calls/{calls['rows'][0]['id']}")
    assert detail.status_code == 200 and detail.json()["errorMessage"] == "Boom"

    system = (await c.get("/api/v1/admin/system")).json()
    checks = {x["name"]: x for x in system["checks"]}
    assert checks["Meta tools service"]["ok"] is True and "1 tools" in checks["Meta tools service"]["detail"]
    assert any(m["name"] == "001_init.sql" for m in system["migrations"]) and system["db"]["size"]


async def test_mrr_excludes_comp_and_expired(admin_client):
    c, _ = admin_client
    before = (await c.get("/api/v1/admin/billing")).json()["mrr"]
    comp = await make_user()
    await add_sub(comp.id, provider="manual", plan="agency", customer=None)
    expired = await make_user()
    await add_sub(expired.id, provider="dodo_once", plan="agency", end=datetime.now(UTC) - timedelta(days=1))
    assert (await c.get("/api/v1/admin/billing")).json()["mrr"] == before
    payer = await make_user()
    await add_sub(payer.id, provider="dodo", plan="pro")
    b = (await c.get("/api/v1/admin/billing")).json()
    assert b["mrr"] == before + 79 and b["comped"] >= 1


def test_plan_mix_summary():
    rows = [
        {"plan": "pro", "billing_interval": "month", "provider": "dodo", "status": "active", "n": 2},
        {"plan": "agency", "billing_interval": "year", "provider": "dodo", "status": "past_due", "n": 1},
        {"plan": "agency", "billing_interval": "month", "provider": "manual", "status": "active", "n": 3},
        {"plan": "starter", "billing_interval": "month", "provider": "manual", "status": "expired", "n": 4},
        {"plan": "starter", "billing_interval": "month", "provider": "dodo", "status": "canceled", "n": 5},
    ]
    s = summarize_plan_mix(rows, users=20)
    assert s["mrr"] == round(2 * 79 + 1990 / 12)
    assert (s["paying"], s["comped"], s["past_due"]) == (3, 3, 1)
    assert s["plan_counts"] == {"free": 14, "starter": 0, "pro": 2, "agency": 4}
