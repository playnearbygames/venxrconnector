"""The platforms served by backend/tools/connectors: the connectors process itself (the kit on mcp 1.x), the MCP
gateway listing and calling their tools, connecting by sign-in page or pasted token, and token renewal."""

from __future__ import annotations

import contextlib
import json
import sys
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.core.database import sessionmaker
from app.core.middleware import utcnow
from app.core.security import decrypt, encrypt
from app.db.models import Connection
from app.mcp import connectors_client, tools_client
from app.services.connections import ProviderError
from app.services.platforms import connect, signin, tokens
from app.services.platforms.registry import SPECS
from tests.conftest import make_user
from tests.test_mcp import link_for, rpc, traces

CONNECTORS = Path(__file__).resolve().parents[1] / "tools" / "connectors"
MCP_HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}


# ---------------- the connectors process ----------------


@pytest.fixture(scope="module")
def host():
    sys.path.insert(0, str(CONNECTORS))
    import host as host_module  # backend/tools/connectors/host.py

    return host_module


def test_every_connector_is_served_and_registered(host):
    folders = {p.parent.name for p in CONNECTORS.glob("*/server.py")}
    assert folders == set(host.PLATFORMS) == set(SPECS)


@contextlib.asynccontextmanager
async def served(host, monkeypatch):
    """The connectors process as an in-process ASGI app, with a known internal key. Yields (client, connectors).
    Entered inside the test itself: the session managers' task groups must start and stop in one task."""
    conns = host.connectors()
    for c in conns.values():
        monkeypatch.setattr(c, "internal_key", "test-key")
    app = host.build_app()
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8813") as client:
            yield client, conns


async def _call(client, platform: str, tool: str, args: dict, headers: dict) -> dict:
    r = await client.post(
        f"/{platform}/mcp",
        json=rpc("tools/call", {"name": tool, "arguments": args}),
        headers={**MCP_HEADERS, **headers},
    )
    assert r.status_code == 200, r.text
    return r.json()["result"]


async def test_host_lists_every_platform_and_tools(host, monkeypatch):
    async with served(host, monkeypatch) as (client, _):
        assert (await client.get("/healthz")).json()["ok"] is True
        r = await client.post("/linkedin_ads/mcp", json=rpc("tools/list"), headers=MCP_HEADERS)
        tools = {t["name"]: t for t in r.json()["result"]["tools"]}
        assert {"list_accounts", "run_report", "get_setup"} <= set(tools)
        assert tools["run_report"]["annotations"]["readOnlyHint"] is True


async def test_kit_checks_caller_token_and_allowed_accounts(host, monkeypatch):
    async with served(host, monkeypatch) as (client, conns):
        li = conns["linkedin_ads"]
        seen: list[str] = []

        async def fake_json(method, url, **kw):
            seen.append(kw["headers"]["Authorization"])
            return {"elements": [{"id": 1, "name": "One", "currency": "USD"}, {"id": 2, "name": "Two"}]}

        monkeypatch.setattr(li, "json", fake_json)
        res = await _call(client, "linkedin_ads", "list_accounts", {}, {})
        assert res["isError"] and "Unauthorized caller" in res["content"][0]["text"]
        res = await _call(client, "linkedin_ads", "list_accounts", {}, {"X-Internal-Key": "test-key"})
        assert res["isError"] and "not connected" in res["content"][0]["text"]

        headers = {"X-Internal-Key": "test-key", "X-Platform-Token": "li-token", "X-Allowed-Accounts": "2"}
        res = await _call(client, "linkedin_ads", "list_accounts", {}, headers)
        assert not res.get("isError"), res
        assert [a["id"] for a in res["structuredContent"]["accounts"]] == ["2"]  # only the enabled account
        assert seen == ["Bearer li-token"]


# ---------------- the gateway ----------------


async def connect_platform(user, platform: str, accounts: list[str], **fields) -> None:
    async with sessionmaker()() as db:
        db.add(
            Connection(
                user_id=user.id,
                platform=platform,
                access_token_enc=encrypt(fields.pop("token", "platform-token")),
                metadata_={"ad_accounts": [{"id": a, "name": f"Account {a}"} for a in accounts]},
                **fields,
            )
        )
        await db.commit()


@pytest.fixture
def connectors(monkeypatch) -> dict:
    """Fake connectors process: LinkedIn Ads with two tools; records tools/call headers and arguments."""
    state: dict = {"calls": [], "error": None}
    monkeypatch.setattr(get_settings(), "enable_google", False)
    connectors_client._cache.clear()

    async def meta_tools(platform):
        return None

    async def fake_rpc(url, label, method, params, headers=None, timeout_s=None):
        if "/linkedin_ads/" not in url:
            raise tools_client.ToolsUnavailable("off")
        if method == "tools/list":
            return {
                "tools": [
                    {"name": "list_accounts", "inputSchema": {}, "annotations": {"readOnlyHint": True}},
                    {"name": "update_objects", "inputSchema": {}, "annotations": {"readOnlyHint": False}},
                ]
            }
        state["calls"].append((params["name"], params["arguments"], headers))
        if state["error"]:
            return {"isError": True, "content": [{"type": "text", "text": state["error"]}]}
        return {"content": [{"type": "text", "text": '{"accounts": []}'}], "structuredContent": {"accounts": []}}

    monkeypatch.setattr(tools_client, "list_tools", meta_tools)
    monkeypatch.setattr(tools_client, "rpc", fake_rpc)
    yield state
    connectors_client._cache.clear()


async def test_tools_listed_only_for_connected_platforms(client, connectors):
    user = await make_user()
    secret = await link_for(user)
    names = {t["name"] for t in (await client.post(f"/mcp/{secret}", json=rpc("tools/list"))).json()["result"]["tools"]}
    assert not any(n.startswith("linkedin_ads_") for n in names)

    await connect_platform(user, "linkedin_ads", ["111", "222"])
    tools = (await client.post(f"/mcp/{secret}", json=rpc("tools/list"))).json()["result"]["tools"]
    by_name = {t["name"]: t for t in tools}
    assert {"linkedin_ads_list_accounts", "linkedin_ads_update_objects"} <= set(by_name)
    assert by_name["linkedin_ads_list_accounts"]["description"].startswith("[LinkedIn Ads]")


async def test_call_sends_token_enabled_accounts_and_write_flag(client, connectors):
    user = await make_user()  # Free plan: one account enabled
    secret = await link_for(user)
    await connect_platform(user, "linkedin_ads", ["111", "222"], token="li-secret")
    await client.post(f"/mcp/{secret}", json=rpc("tools/list"))

    r = await client.post(
        f"/mcp/{secret}", json=rpc("tools/call", {"name": "linkedin_ads_list_accounts", "arguments": {}})
    )
    assert "isError" not in r.json()["result"]
    tool, args, headers = connectors["calls"][-1]
    assert tool == "list_accounts"
    assert headers["X-Platform-Token"] == "li-secret"
    assert headers["X-Internal-Key"] == get_settings().connectors_key
    assert headers["X-Allowed-Accounts"] == "111"
    assert "X-Platform-Write" not in headers

    await client.post(
        f"/mcp/{secret}",
        json=rpc("tools/call", {"name": "linkedin_ads_update_objects", "arguments": {"account_id": "111"}}),
    )
    assert connectors["calls"][-1][2]["X-Platform-Write"] == "1"

    r = await client.post(
        f"/mcp/{secret}",
        json=rpc("tools/call", {"name": "linkedin_ads_update_objects", "arguments": {"account_id": "222"}}),
    )
    assert r.json()["result"]["isError"] and "not enabled" in r.json()["result"]["content"][0]["text"]
    rows = await traces(user.id)
    assert [(t.platform, t.status) for t in rows] == [
        ("linkedin_ads", "success"),
        ("linkedin_ads", "success"),
        ("linkedin_ads", "blocked"),
    ]


async def test_refused_login_marks_reconnect(client, connectors):
    user = await make_user()
    secret = await link_for(user)
    await connect_platform(user, "linkedin_ads", ["111"])
    await client.post(f"/mcp/{secret}", json=rpc("tools/list"))
    connectors["error"] = "Error executing tool list_accounts: LinkedIn Ads: token expired (HTTP 401)"
    r = await client.post(
        f"/mcp/{secret}", json=rpc("tools/call", {"name": "linkedin_ads_list_accounts", "arguments": {}})
    )
    text = r.json()["result"]["content"][0]["text"]
    assert r.json()["result"]["isError"] and "needs to be reconnected" in text
    async with sessionmaker()() as db:
        conn = (await db.execute(select(Connection).where(Connection.user_id == user.id))).scalar_one()
    assert conn.status == "needs_reconnect"


async def test_unconnected_platform_tool_says_connect(client, connectors):
    secret = await link_for(await make_user())
    r = await client.post(f"/mcp/{secret}", json=rpc("tools/call", {"name": "dv360_run_report", "arguments": {}}))
    assert r.json()["result"]["isError"] and "not connected" in r.json()["result"]["content"][0]["text"]


# ---------------- connecting ----------------


async def test_dashboard_lists_platforms(user_client):
    c, _ = user_client
    d = (await c.get("/api/v1/dashboard")).json()
    by_key = {p["key"]: p for p in d["platforms"]}
    assert by_key["trade_desk"]["connect"] == "token" and by_key["trade_desk"]["configured"] is True
    assert by_key["shopify"]["connect"] == "shopify"
    assert by_key["linkedin_ads"]["connect"] == "oauth" and by_key["linkedin_ads"]["connection"] is None


async def test_connect_with_pasted_token(user_client, monkeypatch):
    c, user = user_client

    async def fake_list(platform, token):
        assert (platform, token) == ("trade_desk", "ttd-token")
        return [{"id": "adv1", "name": "Advertiser 1", "business": None}]

    monkeypatch.setattr(tokens, "list_accounts", fake_list)
    r = await c.post("/api/v1/platforms/trade_desk/token", json={"token": "  ttd-token "})
    assert r.status_code == 200 and r.json()["message"] == "The Trade Desk connected: 1 advertiser found"
    rows = (await c.get("/api/v1/accounts")).json()["rows"]
    assert [(x["platform"], x["id"], x["enabled"]) for x in rows] == [("trade_desk", "adv1", True)]
    assert (await c.post("/api/v1/platforms/linkedin_ads/token", json={"token": "x"})).status_code == 409

    async def refused(platform, token):
        raise ProviderError("Connected, but The Trade Desk didn't list your advertisers: bad token")

    monkeypatch.setattr(tokens, "list_accounts", refused)
    r = await c.post("/api/v1/platforms/trade_desk/token", json={"token": "other"})
    assert r.status_code == 422 and "bad token" in r.json()["error"]["message"]


async def test_oauth_connect_round_trip(user_client, monkeypatch):
    c, user = user_client
    s = get_settings()
    r = await c.get("/connect/linkedin_ads", follow_redirects=False)
    assert r.status_code == 303 and "err=" in r.headers["location"]  # no LinkedIn app keys on this server

    monkeypatch.setattr(s, "linkedin_ads_client_id", "li-app")
    monkeypatch.setattr(s, "linkedin_ads_client_secret", "li-secret")
    r = await c.get("/connect/linkedin_ads", follow_redirects=False)
    assert r.status_code == 302
    q = parse_qs(urlsplit(r.headers["location"]).query)
    assert q["client_id"] == ["li-app"] and q["redirect_uri"] == ["http://testserver/oauth/callback"]
    assert q["scope"] == ["r_ads r_ads_reporting"]
    cookie = r.cookies[connect.STATE_COOKIE]

    async def fake_exchange(platform, code, verifier):
        assert (platform, code) == ("linkedin_ads", "the-code") and verifier
        return {"access_token": "li-access", "refresh_token": "li-refresh", "expires_in": 3600}

    async def fake_list(platform, token):
        return [{"id": "9", "name": "Nine", "business": None}]

    monkeypatch.setattr(signin, "exchange", fake_exchange)
    monkeypatch.setattr(tokens, "list_accounts", fake_list)
    r = await c.get(
        "/oauth/callback",
        params={"code": "the-code", "state": "wrong"},
        cookies={connect.STATE_COOKIE: cookie},
        follow_redirects=False,
    )
    assert "err=" in r.headers["location"]
    r = await c.get(
        "/oauth/callback",
        params={"code": "the-code", "state": q["state"][0]},
        cookies={connect.STATE_COOKIE: cookie},
        follow_redirects=False,
    )
    assert "msg=LinkedIn" in r.headers["location"], r.headers["location"]
    async with sessionmaker()() as db:
        conn = (
            await db.execute(
                select(Connection).where(Connection.user_id == user.id, Connection.platform == "linkedin_ads")
            )
        ).scalar_one()
    assert decrypt(conn.access_token_enc) == "li-access" and decrypt(conn.refresh_token_enc) == "li-refresh"
    assert conn.token_expires_at is not None


async def test_expired_token_is_renewed(monkeypatch):
    user = await make_user()
    await connect_platform(
        user,
        "dv360",
        ["5"],
        token="old",
        refresh_token_enc=encrypt("refresh-1"),
        token_expires_at=utcnow() - timedelta(minutes=5),
    )

    async def fake_renew(platform, refresh):
        assert (platform, refresh) == ("dv360", "refresh-1")
        return {"access_token": "new", "expires_in": 3600}

    monkeypatch.setattr(signin, "renew", fake_renew)
    async with sessionmaker()() as db:
        conn = (await db.execute(select(Connection).where(Connection.user_id == user.id))).scalar_one()
        assert await tokens.access_token(db, conn) == "new"
        await db.commit()
    async with sessionmaker()() as db:
        conn = (await db.execute(select(Connection).where(Connection.user_id == user.id))).scalar_one()
        assert decrypt(conn.access_token_enc) == "new" and conn.token_expires_at > utcnow()


def test_headers_for_x_and_extras(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "x_consumer_key", "ck")
    monkeypatch.setattr(s, "x_consumer_secret", "cs")
    h = tokens.headers("x_ads", "tok:sec", allowed=[], write=False)
    assert h["X-Platform-Token"] == "tok" and h["X-Platform-Token-Secret"] == "sec"
    assert h["X-Consumer-Key"] == "ck" and h["X-Allowed-Accounts"] == "-"


def test_clean_shop():
    assert signin.clean_shop("https://admin.shopify.com/store/my-shop/products") == "my-shop.myshopify.com"
    assert signin.clean_shop("my-shop") == "my-shop.myshopify.com"
    with pytest.raises(ProviderError):
        signin.clean_shop("evil.example.com")


# ---------------- platform pages ----------------


async def test_platform_pages(user_client, monkeypatch):
    c, _ = user_client
    advertisers = [{"id": f"adv{i}", "name": f"Advertiser {i}"} for i in range(40)]

    async def fake_list(platform, token):
        return advertisers

    monkeypatch.setattr(tokens, "list_accounts", fake_list)
    listing = (await c.get("/api/v1/platforms")).json()
    assert [p["key"] for p in listing["platforms"]] == list(SPECS)
    assert set(listing["kindTitles"]) == {sp.kind for sp in SPECS.values()}
    assert (await c.get("/api/v1/platforms/tiktok")).status_code == 404

    page = (await c.get("/api/v1/platforms/trade_desk")).json()
    assert page["connection"] is None and page["accounts"] == [] and page["examples"]
    assert page["levels"]["adset"] == "Ad group"

    await c.post("/api/v1/platforms/trade_desk/token", json={"token": "ttd"})
    page = (await c.get("/api/v1/platforms/trade_desk")).json()
    limit = page["plan"]["accounts"]
    assert page["connection"]["status"] == "active" and len(page["accounts"]) == 40
    assert sum(a["enabled"] for a in page["accounts"]) == limit

    r = await c.put("/api/v1/platforms/trade_desk/accounts", json={"enabled": ["adv3", "nope"]})
    body = r.json()
    assert r.status_code == 200 and body["message"] == "Saved: 1 advertiser enabled"
    assert [a["id"] for a in body["accounts"] if a["enabled"]] == ["adv3"]

    too_many = [a["id"] for a in advertisers[: limit + 1]]
    r = await c.put("/api/v1/platforms/trade_desk/accounts", json={"enabled": too_many})
    assert r.status_code == 422 and r.json()["error"]["code"] == "over_limit"


async def test_platform_page_lists_tools(user_client, connectors):
    c, _ = user_client
    page = (await c.get("/api/v1/platforms/linkedin_ads")).json()
    assert page["toolsAvailable"] is True
    assert {(t["name"], t["readOnly"]) for t in page["toolList"]} == {
        ("linkedin_ads_list_accounts", True),
        ("linkedin_ads_update_objects", False),
    }
    assert (await c.get("/api/v1/platforms/dv360")).json()["toolsAvailable"] is False


# ---------------- Meta / Google results show only enabled accounts ----------------


def test_hide_disabled_accounts():
    from app.mcp.account_filter import hide_disabled_accounts

    body = {
        "accounts": [{"id": "act_111111"}, {"id": "act_222222"}],
        "campaigns": [{"id": "9", "account_id": "222222"}, {"id": "8", "account_id": "111111"}],
        "count": 2,
        "act_222222": {"spend": 5},
    }
    result = {"content": [{"type": "text", "text": json.dumps(body)}], "structuredContent": body}
    out = hide_disabled_accounts(result, {"222222"}, "{n} held back")
    data = json.loads(out["content"][0]["text"])
    assert data["accounts"] == [{"id": "act_111111"}] and data["campaigns"] == [{"id": "8", "account_id": "111111"}]
    assert data["count"] == 1 and "act_222222" not in data
    assert out["content"][-1]["text"] == "1 held back" and "structuredContent" not in out
    assert hide_disabled_accounts(result, set(), "x") is result
    assert hide_disabled_accounts(result, {"333333"}, "x") is result


def test_frontend_platform_list_is_current():
    """The pre-rendered home page lists platforms from frontend/src/lib/platforms.json."""
    from app.services.platforms import export

    assert export.OUT.read_text(encoding="utf-8") == export.render(), (
        "frontend/src/lib/platforms.json is out of date: run `python -m app.services.platforms.export` in backend/"
    )
