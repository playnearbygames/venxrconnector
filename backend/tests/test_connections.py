"""Ad-platform connect flows and stored connections (token refresh, reconnect flag)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import pytest

from app.core.config import get_settings
from app.core.database import sessionmaker
from app.core.security import decrypt, encrypt
from app.db.models import Connection
from app.services import connections, google, meta
from app.services.connections import ProviderError
from tests.conftest import make_user


@pytest.fixture
def platforms(monkeypatch):
    s = get_settings()
    for key, value in {
        "meta_app_id": "app",
        "meta_app_secret": "secret",
        "meta_config_id": "",
        "google_client_id": "gid",
        "google_client_secret": "gsecret",
        "google_ads_developer_token": "dev",
    }.items():
        monkeypatch.setattr(s, key, value)
    monkeypatch.setattr(s, "enable_google", False)
    return s


def location(r) -> tuple[str, dict[str, str]]:
    loc = urlparse(r.headers["location"])
    return loc.path, {k: v[0] for k, v in parse_qs(loc.query).items()}


async def get_conn(user_id, platform: str) -> Connection | None:
    async with sessionmaker()() as db:
        return await connections.get_connection(db, user_id, platform)


async def test_connect_requires_login(client, platforms):
    r = await client.get("/connect/meta")
    assert r.status_code == 303 and location(r) == ("/login", {"next": "/connect/meta"})


async def test_google_hidden_unless_enabled(user_client, platforms):
    c, _ = user_client
    assert (await c.get("/connect/google")).status_code == 404
    assert (await c.get("/oauth/google/callback")).status_code == 404


async def test_meta_connect_flow(user_client, platforms, monkeypatch):
    c, user = user_client
    r = await c.get("/connect/meta")
    assert r.status_code == 302
    url = urlparse(r.headers["location"])
    q = parse_qs(url.query)
    assert url.netloc == "business.facebook.com" and q["redirect_uri"] == ["http://testserver/oauth/meta/callback"]
    state = q["state"][0]

    expires = datetime.now(UTC) + timedelta(days=60)

    async def exchange(code):
        assert code == "abc"
        return "EAA-meta-token", expires, ["ads_read", "business_management"]

    async def me(token):
        return {"id": "fb-1", "name": "Pat"}

    async def accounts(token):
        return [
            {"id": "act_1", "name": "A", "currency": "USD", "status": "ACTIVE", "business": None},
            {"id": "act_2", "name": "B", "currency": "EUR", "status": "ACTIVE", "business": "Biz"},
        ]

    monkeypatch.setattr(meta, "exchange_code", exchange)
    monkeypatch.setattr(meta, "get_me", me)
    monkeypatch.setattr(meta, "list_ad_accounts", accounts)
    r = await c.get("/oauth/meta/callback", params={"code": "abc", "state": state})
    assert location(r) == ("/dashboard", {"msg": "Meta Ads connected: 2 ad accounts found"})

    conn = await get_conn(user.id, "meta")
    assert conn is not None and conn.status == "active" and conn.external_account_name == "Pat"
    assert conn.access_token_enc != "EAA-meta-token" and decrypt(conn.access_token_enc) == "EAA-meta-token"
    assert [a["id"] for a in conn.metadata_["ad_accounts"]] == ["act_1", "act_2"]


async def test_meta_callback_state_mismatch_and_errors(user_client, platforms, monkeypatch):
    c, _ = user_client
    await c.get("/connect/meta")
    r = await c.get("/oauth/meta/callback", params={"code": "abc", "state": "forged"})
    assert location(r)[1]["err"].startswith("OAuth state mismatch")

    r = await c.get("/oauth/meta/callback", params={"error": "access_denied", "error_description": "User said no"})
    assert location(r)[1]["err"] == "Connection cancelled: User said no"

    r = await c.get("/connect/meta")
    state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]

    async def refuse(code):
        raise ProviderError("Meta didn't grant ads_read. Connect again and allow access to your ad accounts.")

    monkeypatch.setattr(meta, "exchange_code", refuse)
    r = await c.get("/oauth/meta/callback", params={"code": "abc", "state": state})
    assert location(r)[1]["err"].startswith("Could not connect Meta: Meta didn't grant ads_read")


async def test_google_connect_flow(user_client, platforms, monkeypatch):
    platforms.enable_google = True
    c, user = user_client
    r = await c.get("/connect/google")
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert q["access_type"] == ["offline"] and "adwords" in q["scope"][0]

    async def exchange(code):
        return google.GoogleTokens(
            "ya29-access",
            "1//refresh",
            datetime.now(UTC) + timedelta(hours=1),
            "openid email https://www.googleapis.com/auth/adwords",
            "sub-1",
            "pat@example.test",
        )

    async def accounts(token):
        return [{"id": "123-456-7890", "name": "Shop", "currency": "USD", "status": "ENABLED", "business": None}]

    monkeypatch.setattr(google, "exchange_code", exchange)
    monkeypatch.setattr(google, "list_accounts", accounts)
    r = await c.get("/oauth/google/callback", params={"code": "abc", "state": q["state"][0]})
    assert location(r) == ("/dashboard", {"msg": "Google Ads connected: 1 account found"})
    conn = await get_conn(user.id, "google")
    assert conn is not None and decrypt(conn.refresh_token_enc) == "1//refresh"


async def test_google_access_token_refreshes_and_saves(monkeypatch):
    user = await make_user()
    async with sessionmaker()() as db:
        await connections.upsert_connection(
            db,
            user_id=user.id,
            platform="google",
            external_account_id="s",
            external_account_name="e",
            access_token="old",
            refresh_token="1//refresh",
            expires_at=datetime.now(UTC) + timedelta(seconds=10),
            scopes="adwords",
        )
        await db.commit()

    async def fake_refresh(token):
        assert token == "1//refresh"
        return "fresh", datetime.now(UTC) + timedelta(hours=1)

    monkeypatch.setattr(google, "refresh", fake_refresh)
    async with sessionmaker()() as db:
        conn = await connections.get_connection(db, user.id, "google")
        assert await connections.google_access_token(db, conn) == "fresh"
        await db.commit()
    stored = await get_conn(user.id, "google")
    assert decrypt(stored.access_token_enc) == "fresh"
    async with sessionmaker()() as db:  # now valid: no second refresh
        conn = await connections.get_connection(db, user.id, "google")
        monkeypatch.setattr(google, "refresh", None)
        assert await connections.google_access_token(db, conn) == "fresh"


async def test_mark_needs_reconnect_and_reconnect_clears_it():
    user = await make_user()
    async with sessionmaker()() as db:
        db.add(Connection(user_id=user.id, platform="meta", access_token_enc=encrypt("t")))
        await db.commit()
    conn = await get_conn(user.id, "meta")
    async with sessionmaker()() as db:
        await connections.mark_needs_reconnect(db, conn.id, "Meta API error 190: expired")
        await db.commit()
    conn = await get_conn(user.id, "meta")
    assert conn.status == "needs_reconnect" and "190" in conn.last_error
    async with sessionmaker()() as db:
        await connections.upsert_connection(
            db,
            user_id=user.id,
            platform="meta",
            external_account_id="x",
            external_account_name="y",
            access_token="t2",
            expires_at=None,
            scopes="",
        )
        await db.commit()
    conn = await get_conn(user.id, "meta")
    assert conn.status == "active" and conn.last_error is None


async def test_no_refresh_token_needs_reconnect():
    user = await make_user()
    async with sessionmaker()() as db:
        db.add(Connection(user_id=user.id, platform="google", access_token_enc=encrypt("t")))
        await db.commit()
        conn = await connections.get_connection(db, user.id, "google")
        with pytest.raises(ProviderError) as exc:
            await connections.google_access_token(db, conn)
    assert exc.value.reconnect is True
