"""Core platform behaviour: security headers, CSRF, rate limits, protected-by-default routers."""

from __future__ import annotations

import httpx

from app.core import ratelimit
from app.core.security import decrypt, encrypt, hash_password, verify_password


async def test_health_and_security_headers(client: httpx.AsyncClient):
    r = await client.get("/health")
    assert r.status_code == 200
    for h in (
        "x-content-type-options",
        "x-frame-options",
        "referrer-policy",
        "content-security-policy",
        "permissions-policy",
    ):
        assert h in r.headers, h


async def test_csrf_header_required_for_api_writes(client: httpx.AsyncClient):
    r = await client.post("/api/v1/auth/logout", headers={"X-Requested-With": ""})
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "csrf"


async def test_user_routes_require_login(client: httpx.AsyncClient):
    r = await client.get("/api/v1/account")
    assert r.status_code == 401


async def test_admin_routes_hidden(user_client):
    c, _ = user_client
    r = await c.get("/api/v1/admin/overview")
    assert r.status_code == 404


async def test_global_rate_limit(client: httpx.AsyncClient, monkeypatch):
    monkeypatch.setitem(ratelimit.POLICIES, "global", ratelimit.Policy(3, 60))
    codes = [(await client.get("/health")).status_code for _ in range(5)]
    assert codes[:3] == [200, 200, 200] and codes[3:] == [429, 429]


async def test_body_size_limit(client: httpx.AsyncClient):
    r = await client.post(
        "/api/v1/auth/login", content=b"x" * (2 * 1024 * 1024), headers={"content-type": "application/json"}
    )
    assert r.status_code == 413


def test_crypto_roundtrip():
    assert decrypt(encrypt("secret")) == "secret"
    h = hash_password("pw-123456")
    assert verify_password("pw-123456", h) and not verify_password("nope", h)
