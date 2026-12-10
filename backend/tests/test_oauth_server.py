"""MCP OAuth 2.1 server: metadata, registration, authorize → consent → token (PKCE), refresh rotation, revoke."""

from __future__ import annotations

import base64
import hashlib
import secrets
from urllib.parse import parse_qs, urlparse

import httpx

from app.core import ratelimit

REDIRECT = "https://claude.ai/api/mcp/auth_callback"
FORM = {"content-type": "application/x-www-form-urlencoded"}


def pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


async def register(c: httpx.AsyncClient, **extra) -> dict:
    body = {
        "redirect_uris": [REDIRECT],
        "client_name": "Claude",
        "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        **extra,
    }
    r = await c.post("/register", json=body)
    assert r.status_code == 201, r.text
    return r.json()


async def authorize(c: httpx.AsyncClient, client_id: str, challenge: str, **extra) -> httpx.Response:
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": REDIRECT,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": "st-123",
        "scope": "ads",
        "resource": "http://testserver/mcp",
        **extra,
    }
    return await c.get("/authorize", params=params)


async def approve(user_c: httpx.AsyncClient, location: str, approve_it: bool = True) -> dict[str, str]:
    req = parse_qs(urlparse(location).query)["req"][0]
    r = await user_c.post("/api/v1/oauth/consent", json={"requestId": req, "approve": approve_it})
    assert r.status_code == 200, r.text
    redirect = urlparse(r.json()["redirect"])
    assert f"{redirect.scheme}://{redirect.netloc}{redirect.path}" == REDIRECT
    return {k: v[0] for k, v in parse_qs(redirect.query).items()}


async def token(c: httpx.AsyncClient, **form) -> httpx.Response:
    return await c.post("/token", data=form, headers=FORM)


async def mcp_ping(c: httpx.AsyncClient, access: str) -> int:
    r = await c.post(
        "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers={"Authorization": f"Bearer {access}"}
    )
    return r.status_code


async def test_metadata(client):
    r = await client.get("/.well-known/oauth-authorization-server")
    m = r.json()
    assert r.status_code == 200 and m["issuer"].rstrip("/") == "http://testserver"
    assert m["authorization_endpoint"] == "http://testserver/authorize" and m["code_challenge_methods_supported"] == [
        "S256"
    ]
    assert m["registration_endpoint"] == "http://testserver/register" and m["revocation_endpoint"]
    for path in ("/.well-known/oauth-protected-resource/mcp", "/.well-known/oauth-protected-resource"):
        res = (await client.get(path)).json()
        assert res["resource"] == "http://testserver/mcp" and res["scopes_supported"] == ["ads"]


async def test_full_flow_pkce_refresh_revoke(client, user_client):
    user_c, user = user_client
    reg = await register(client)
    verifier, challenge = pkce()

    r = await authorize(client, reg["client_id"], challenge)
    assert r.status_code == 302 and r.headers["location"].startswith("http://testserver/oauth/consent?req=")
    req = parse_qs(urlparse(r.headers["location"]).query)["req"][0]

    info = await user_c.get(f"/api/v1/oauth/consent/{req}")
    assert info.json() == {"clientName": "Claude", "redirectHost": "claude.ai", "email": user.email}
    assert (await client.get(f"/api/v1/oauth/consent/{req}")).status_code == 401  # login required

    back = await approve(user_c, r.headers["location"])
    assert back["state"] == "st-123" and back["code"]
    assert (await user_c.get(f"/api/v1/oauth/consent/{req}")).status_code == 410  # request used up

    base = {
        "grant_type": "authorization_code",
        "code": back["code"],
        "redirect_uri": REDIRECT,
        "client_id": reg["client_id"],
    }
    bad = await token(client, **base, code_verifier="x" * 50)
    assert bad.status_code == 400 and bad.json()["error"] == "invalid_grant"
    ok = await token(client, **base, code_verifier=verifier)
    assert ok.status_code == 200, ok.text
    t1 = ok.json()
    assert t1["access_token"].startswith("vxa_") and t1["refresh_token"].startswith("vxr_rt_")
    assert t1["token_type"] == "Bearer" and t1["expires_in"] == 3600
    again = await token(client, **base, code_verifier=verifier)
    assert again.status_code == 400  # single-use code
    assert await mcp_ping(client, t1["access_token"]) == 200

    refreshed = await token(
        client, grant_type="refresh_token", refresh_token=t1["refresh_token"], client_id=reg["client_id"]
    )
    assert refreshed.status_code == 200, refreshed.text
    t2 = refreshed.json()
    assert t2["refresh_token"] != t1["refresh_token"]
    reuse = await token(
        client, grant_type="refresh_token", refresh_token=t1["refresh_token"], client_id=reg["client_id"]
    )
    assert reuse.status_code == 400  # rotated
    assert await mcp_ping(client, t1["access_token"]) == 401
    assert await mcp_ping(client, t2["access_token"]) == 200

    r = await client.post("/revoke", data={"token": t2["access_token"], "client_id": reg["client_id"]}, headers=FORM)
    assert r.status_code == 200
    assert await mcp_ping(client, t2["access_token"]) == 401


async def test_deny(client, user_client):
    user_c, _ = user_client
    reg = await register(client)
    _, challenge = pkce()
    r = await authorize(client, reg["client_id"], challenge)
    back = await approve(user_c, r.headers["location"], approve_it=False)
    assert back == {"error": "access_denied", "error_description": "The user denied access", "state": "st-123"}


async def test_confidential_client_needs_secret(client, user_client):
    user_c, _ = user_client
    reg = await register(client, token_endpoint_auth_method="client_secret_post")
    assert reg["client_secret"]
    verifier, challenge = pkce()
    back = await approve(user_c, (await authorize(client, reg["client_id"], challenge)).headers["location"])
    base = {
        "grant_type": "authorization_code",
        "code": back["code"],
        "redirect_uri": REDIRECT,
        "client_id": reg["client_id"],
        "code_verifier": verifier,
    }
    assert (await token(client, **base)).status_code == 401
    assert (await token(client, **base, client_secret="wrong")).status_code == 401
    assert (await token(client, **base, client_secret=reg["client_secret"])).status_code == 200


async def test_authorize_validation(client):
    reg = await register(client)
    _, challenge = pkce()
    r = await authorize(client, reg["client_id"], challenge, resource="https://other.example/mcp")
    assert r.status_code == 302 and "error=invalid_request" in r.headers["location"]
    assert r.headers["location"].startswith(REDIRECT)
    r = await authorize(client, reg["client_id"], challenge, redirect_uri="https://evil.example/cb")
    assert r.status_code == 400  # unregistered redirect_uri: never redirected to
    r = await authorize(client, reg["client_id"], challenge, code_challenge_method="plain")
    assert "error=invalid_request" in r.headers.get("location", "") or r.status_code == 400
    r = await authorize(client, "unknown-client", challenge)
    assert r.status_code == 400


async def test_registration_rejects_dangerous_redirects(client):
    for uri in ("javascript:alert(1)", "http://evil.example/cb"):
        r = await client.post("/register", json={"redirect_uris": [uri], "token_endpoint_auth_method": "none"})
        assert r.status_code == 400, uri
    r = await client.post(
        "/register", json={"redirect_uris": ["http://localhost:3334/cb"], "token_endpoint_auth_method": "none"}
    )
    assert r.status_code == 201


async def test_expired_consent_request(user_client):
    user_c, _ = user_client
    assert (await user_c.get("/api/v1/oauth/consent/does-not-exist")).status_code == 410
    r = await user_c.post("/api/v1/oauth/consent", json={"requestId": "nope", "approve": True})
    assert r.status_code == 410


async def test_oauth_server_rate_limit(client, monkeypatch):
    monkeypatch.setitem(ratelimit.POLICIES, "oauth_server", ratelimit.Policy(2, 60))
    codes = [(await client.post("/register", json={"redirect_uris": [REDIRECT]})).status_code for _ in range(3)]
    assert codes[2] == 429
