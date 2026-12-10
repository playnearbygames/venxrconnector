"""Public metadata, tool list (both cached for 60 s) and data-deletion status."""

from __future__ import annotations

import pytest

from app.api.routes import public
from app.core.config import get_settings
from app.mcp import tools_client
from tests.test_dashboard import sql


@pytest.fixture(autouse=True)
def _fresh_cache():
    public.clear_cache()
    yield
    public.clear_cache()


@pytest.fixture
def tool_calls(monkeypatch):
    calls = []

    async def names():
        calls.append(1)
        return {"meta": ["a", "b", "c"], "google": ["g1"]}

    monkeypatch.setattr(tools_client, "tool_names", names)
    return calls


async def test_meta_payload_and_cache(client, monkeypatch, tool_calls):
    s = get_settings()
    monkeypatch.setattr(s, "enable_google", True)
    for field in (
        "google_login_client_id",
        "google_login_client_secret",
        "google_client_id",
        "google_client_secret",
        "microsoft_client_id",
        "linkedin_client_id",
        "facebook_login_app_id",
        "meta_app_id",
    ):
        monkeypatch.setattr(s, field, "")
    monkeypatch.setattr(s, "github_client_id", "gh")
    monkeypatch.setattr(s, "github_client_secret", "gh-secret")
    monkeypatch.setattr(s, "meta_app_id", "123")
    monkeypatch.setattr(s, "meta_app_secret", "shh")

    r = await client.get("/api/v1/meta")
    assert r.status_code == 200
    d = r.json()
    assert d["brand"] == s.company_name and d["mcpUrl"] == "http://testserver/mcp"
    assert d["toolCounts"] == {"meta": 3, "google": 1, "connectors": 0, "total": 4}
    assert {p["key"] for p in d["platforms"]} >= {"dv360", "linkedin_ads", "shopify"}
    assert [p["id"] for p in d["plans"]] == ["free", "starter", "pro", "agency"]
    assert set(d["plans"][2]) == {
        "id",
        "name",
        "tagline",
        "monthly",
        "yearly",
        "calls",
        "accounts",
        "features",
        "highlight",
    }
    assert d["billing"]["provider"] == "dodo" and set(d["billing"]) == {"provider", "ready", "oneTime"}
    assert d["authProviders"] == [{"id": "github", "label": "GitHub"}, {"id": "facebook", "label": "Facebook"}]
    assert "shh" not in r.text and "gh-secret" not in r.text

    await client.get("/api/v1/meta")
    assert len(tool_calls) == 1  # served from the cache


async def test_tool_count_floor(client, monkeypatch):
    async def none():
        return {"meta": [], "google": []}

    monkeypatch.setattr(tools_client, "tool_names", none)
    assert (await client.get("/api/v1/meta")).json()["toolCounts"]["total"] == 170


async def test_tools_cached(client, tool_calls):
    r1 = await client.get("/api/v1/tools")
    r2 = await client.get("/api/v1/tools")
    assert r1.json() == r2.json()
    assert {k: r1.json()[k] for k in ("meta", "google")} == {"meta": ["a", "b", "c"], "google": ["g1"]}
    assert r1.json()["others"]["linkedin_ads"] == []  # the connectors process isn't running in tests
    assert len(tool_calls) == 1


async def test_data_deletion_status(client):
    await sql(
        "insert into deletion_requests(confirmation_code, platform, external_user_id) values ('abc123', 'meta', '9')"
        " on conflict do nothing"
    )
    r = await client.get("/api/v1/data-deletion/abc123")
    assert r.status_code == 200 and r.json() == {"code": "abc123", "status": "completed"}
    assert (await client.get("/api/v1/data-deletion/nope")).status_code == 404
