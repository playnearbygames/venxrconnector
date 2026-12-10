"""Dashboard overview, private link, connection refresh/disconnect, OAuth apps and the ad-account choice."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from app.core.database import sessionmaker
from app.core.security import encrypt
from app.mcp import tools_client

ACCOUNTS = [
    {"id": "act_111", "name": "Shop A", "currency": "USD", "status": "1"},
    {"id": "act_222", "name": "Shop B", "currency": "EUR", "status": "1"},
]


async def sql(statement: str, **params) -> list[dict]:
    async with sessionmaker()() as db:
        result = await db.execute(text(statement), params)
        rows = [dict(r) for r in result.mappings().all()] if result.returns_rows else []
        await db.commit()
        return rows


async def add_connection(user_id: uuid.UUID, platform: str = "meta", accounts: list | None = None, **meta) -> uuid.UUID:
    rows = await sql(
        """insert into connections(user_id, platform, external_account_id, external_account_name, access_token_enc,
                                   metadata, token_expires_at)
           values (:u, :p, 'fb-1', 'Jane', :tok, cast(:m as jsonb), now() + interval '50 days') returning id""",
        u=user_id,
        p=platform,
        tok=encrypt("EAAsecret-token-value"),
        m=json.dumps({"ad_accounts": ACCOUNTS if accounts is None else accounts, **meta}),
    )
    return rows[0]["id"]


async def add_call(user_id: uuid.UUID, tool: str = "get_campaigns", status: str = "success", days_ago: float = 0, **kw):
    await sql(
        """insert into tool_calls(user_id, tool_name, platform, status, billable, duration_ms, error_message,
                                  created_at)
           values (:u, :t, :p, :s, :s <> 'blocked', 120, :e, now() - make_interval(secs => :secs))""",
        u=user_id,
        t=tool,
        p=kw.get("platform", "meta"),
        s=status,
        e=kw.get("error"),
        secs=days_ago * 86400,
    )


async def add_oauth_app(user_id: uuid.UUID, name: str = "Claude") -> str:
    client_id = f"client-{uuid.uuid4().hex[:8]}"
    await sql(
        "insert into oauth_clients(client_id, info) values (:c, cast(:i as jsonb))",
        c=client_id,
        i=json.dumps({"client_name": name, "redirect_uris": ["https://claude.ai/cb"]}),
    )
    await sql(
        """insert into oauth_tokens(client_id, user_id, access_hash, refresh_hash, access_expires_at,
                                    refresh_expires_at)
           values (:c, :u, :a, :r, now() + interval '1 hour', now() + interval '30 days')""",
        c=client_id,
        u=user_id,
        a=uuid.uuid4().hex,
        r=uuid.uuid4().hex,
    )
    return client_id


@pytest.fixture(autouse=True)
def _no_tool_services(monkeypatch):
    async def names():
        return {"meta": ["get_campaigns", "create_ad"], "google": []}

    monkeypatch.setattr(tools_client, "tool_names", names)


async def test_dashboard_payload(user_client):
    c, user = user_client
    await add_connection(user.id, accounts_synced_at="2026-11-01T00:00:00Z")
    await add_call(user.id)
    await add_call(user.id, status="error", error="boom")
    await add_call(user.id, status="blocked")
    await add_call(user.id, days_ago=40)
    client_id = await add_oauth_app(user.id)

    r = await c.get("/api/v1/dashboard")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["serverUrl"] == "http://testserver/mcp"
    assert d["privateLink"].startswith("http://testserver/mcp/vxr_")
    meta = d["connections"]["meta"]
    assert meta["accountName"] == "Jane" and meta["status"] == "active" and meta["syncedAt"] == "2026-11-01T00:00:00Z"
    assert [a["id"] for a in meta["accounts"]] == ["act_111", "act_222"]
    assert d["connections"]["google"] is None
    assert d["plan"] == {"id": "free", "name": "Free", "calls": 50, "accounts": 1, "subscriptionStatus": None}
    u = d["usage"]
    assert (u["total"], u["last30"], u["errors30"], u["thisMonth"] >= 2) == (4, 3, 1, True)
    assert sum(p["calls"] for p in u["byPlatform"]) == u["thisMonth"]
    assert u["enabledAccounts"] == 1
    assert len(u["daily"]) == 14 and sum(x["calls"] for x in u["daily"]) == 3
    assert len(u["recent"]) == 4 and u["recent"][0]["toolName"] == "get_campaigns"
    assert [a["clientId"] for a in d["oauthApps"]] == [client_id]
    assert d["tools"]["meta"] == ["get_campaigns", "create_ad"]
    assert "EAAsecret" not in r.text and "access_token" not in r.text.lower()

    # The private link is stable across requests
    assert (await c.get("/api/v1/dashboard")).json()["privateLink"] == d["privateLink"]


async def test_regenerate_link(user_client):
    c, _ = user_client
    old = (await c.get("/api/v1/dashboard")).json()["privateLink"]
    r = await c.post("/api/v1/mcp-link/regenerate")
    assert r.status_code == 200
    new = r.json()["privateLink"]
    assert new != old and (await c.get("/api/v1/dashboard")).json()["privateLink"] == new


async def test_refresh_accounts(user_client, monkeypatch):
    c, user = user_client
    from app.services import meta

    seen = []

    async def fake_list(token):
        seen.append(token)
        return [{"id": "act_9", "name": "New", "currency": "GBP", "status": "1"}]

    monkeypatch.setattr(meta, "list_ad_accounts", fake_list)
    assert (await c.post("/api/v1/connections/meta/refresh")).status_code == 404  # not connected yet
    await add_connection(user.id)
    r = await c.post("/api/v1/connections/meta/refresh")
    assert r.status_code == 200, r.text
    assert r.json()["message"] == "Ad accounts refreshed: 1 found"
    assert seen == ["EAAsecret-token-value"]
    row = (await sql("select metadata from connections where user_id = :u", u=user.id))[0]["metadata"]
    assert row["ad_accounts"][0]["id"] == "act_9" and row["accounts_synced_at"]


async def test_refresh_revoked_token_marks_reconnect(user_client, monkeypatch):
    c, user = user_client
    from app.services import connections, meta

    async def fail(token):
        raise connections.ProviderError("Session has expired", True)

    monkeypatch.setattr(meta, "list_ad_accounts", fail)
    await add_connection(user.id)
    r = await c.post("/api/v1/connections/meta/refresh")
    assert r.status_code == 502 and r.json()["error"]["message"] == "Session has expired"
    row = (await sql("select status, last_error from connections where user_id = :u", u=user.id))[0]
    assert row == {"status": "needs_reconnect", "last_error": "Session has expired"}


async def test_google_hidden_when_disabled(user_client, monkeypatch):
    c, _ = user_client
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "enable_google", False)
    assert (await c.post("/api/v1/connections/google/refresh")).status_code == 404
    assert (await c.post("/api/v1/connections/tiktok/refresh")).status_code == 404  # not a known platform
    assert (await c.post("/api/v1/connections/Bad-Name!/refresh")).status_code == 422


async def test_disconnect(user_client):
    c, user = user_client
    await add_connection(user.id)
    r = await c.delete("/api/v1/connections/meta")
    assert r.status_code == 204
    assert await sql("select id from connections where user_id = :u", u=user.id) == []


async def test_revoke_oauth_app(user_client):
    c, user = user_client
    client_id = await add_oauth_app(user.id)
    assert (await c.delete(f"/api/v1/oauth-apps/{client_id}")).status_code == 204
    assert (await c.get("/api/v1/dashboard")).json()["oauthApps"] == []


async def test_accounts_get_and_put(user_client):
    c, user = user_client
    await add_connection(user.id)
    r = await c.get("/api/v1/accounts")
    assert r.status_code == 200
    d = r.json()
    assert d["plan"]["accounts"] == 1 and d["metaConnected"] is True
    assert [(x["id"], x["enabled"]) for x in d["rows"]] == [("111", True), ("222", False)]

    r = await c.put("/api/v1/accounts", json={"enabled": ["111", "222"]})
    assert r.status_code == 422
    assert r.json()["error"]["message"] == "The Free plan allows 1 ad account. Upgrade for more."

    r = await c.put("/api/v1/accounts", json={"enabled": ["222"]})
    assert r.status_code == 200, r.text
    assert r.json()["message"] == "Saved: 1 ad account enabled"
    assert [(x["id"], x["enabled"]) for x in r.json()["rows"]] == [("111", False), ("222", True)]

    # A paid plan allows more
    await sql(
        """insert into subscriptions(user_id, provider, provider_subscription_id, plan, status, current_period_end)
           values (:u, 'manual', :s, 'starter', 'active', :end)""",
        u=user.id,
        s=f"manual_{uuid.uuid4()}",
        end=datetime.now(UTC) + timedelta(days=30),
    )
    r = await c.put("/api/v1/accounts", json={"enabled": ["111", "222"]})
    assert r.status_code == 200 and all(x["enabled"] for x in r.json()["rows"])


async def test_dashboard_requires_login(client):
    assert (await client.get("/api/v1/dashboard")).status_code == 401
    assert (await client.put("/api/v1/accounts", json={"enabled": []})).status_code == 401
