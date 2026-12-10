"""Social sign-in: the redirect flow and the account-linking rules."""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.core.database import sessionmaker
from app.db.models import AuthIdentity, User
from app.services import social
from app.services.social import Profile
from tests.conftest import make_user, unique_email


@pytest.fixture(autouse=True)
def providers(monkeypatch):
    """GitHub, Google and Microsoft configured; profiles come from `profile_box` instead of the network."""
    s = get_settings()
    for key in (
        "github_client_id",
        "github_client_secret",
        "google_login_client_id",
        "google_login_client_secret",
        "microsoft_client_id",
        "microsoft_client_secret",
    ):
        monkeypatch.setattr(s, key, f"test-{key}")
    for key in ("linkedin_client_id", "facebook_login_app_id", "meta_app_id"):
        monkeypatch.setattr(s, key, "")


@pytest.fixture
def profile_box(monkeypatch) -> dict:
    box: dict = {}

    async def fake_finish(flow, code):
        assert code == "the-code"
        return box["profile"]

    monkeypatch.setattr(social, "finish_flow", fake_finish)
    return box


async def sign_in(
    c: httpx.AsyncClient, provider: str, *, mode: str | None = None, next_path: str | None = None
) -> httpx.Response:
    params = {k: v for k, v in {"mode": mode, "next": next_path}.items() if v}
    start = await c.get(f"/auth/{provider}/start", params=params)
    assert start.status_code == 302, start.text
    state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
    return await c.get(f"/auth/{provider}/callback", params={"code": "the-code", "state": state})


def query(r: httpx.Response) -> tuple[str, dict[str, str]]:
    loc = urlparse(r.headers["location"])
    return loc.path, {k: v[0] for k, v in parse_qs(loc.query).items()}


async def identities(user_id) -> list[AuthIdentity]:
    async with sessionmaker()() as db:
        return list((await db.execute(select(AuthIdentity).where(AuthIdentity.user_id == user_id))).scalars())


async def test_start_redirects_to_provider_with_pkce(client):
    r = await client.get("/auth/google/start", params={"next": "https://evil.example/x"})
    assert r.status_code == 302
    url = urlparse(r.headers["location"])
    q = parse_qs(url.query)
    assert url.netloc == "accounts.google.com"
    assert q["code_challenge_method"] == ["S256"] and q["redirect_uri"] == ["http://testserver/auth/google/callback"]
    flow = social.FlowState.unseal(r.cookies["auth_flow"])
    assert flow is not None and flow.next == "/dashboard" and flow.verifier  # off-site next replaced
    assert "httponly" in r.headers["set-cookie"].lower() and "samesite=lax" in r.headers["set-cookie"].lower()


async def test_disabled_provider(client):
    r = await client.get("/auth/linkedin/start")
    path, q = query(r)
    assert path == "/login" and "isn’t available" in q["err"]
    r = await client.get("/auth/myspace/start")
    assert query(r)[0] == "/login"


async def test_new_user_from_verified_profile(client, profile_box):
    email = unique_email("gh")
    profile_box["profile"] = Profile("gh-1-" + email, email, True, "Octo Cat", "https://x/avatar.png")
    r = await sign_in(client, "github", next_path="/dashboard/billing")
    path, q = query(r)
    assert path == "/dashboard/billing" and q["msg"].startswith("Welcome")
    assert "sid" in r.cookies
    async with sessionmaker()() as db:
        user = (await db.execute(select(User).where(User.email == email))).scalar_one()
    assert user.password_hash is None and user.email_verified_at is not None and user.name == "Octo Cat"
    assert [i.provider for i in await identities(user.id)] == ["github"]

    # Signing in again with the same identity goes to the same user.
    client.cookies.clear()
    r = await sign_in(client, "github")
    assert query(r) == ("/dashboard", {}) and "sid" in r.cookies


async def test_verified_email_links_existing_account(client, profile_box):
    user = await make_user()
    profile_box["profile"] = Profile("g-" + user.email, user.email, True, "Name", None)
    r = await sign_in(client, "google")
    path, q = query(r)
    assert path == "/dashboard" and q["msg"] == "Google is now linked to your account."
    assert [i.provider for i in await identities(user.id)] == ["google"]


async def test_unverified_email_never_takes_over(client, profile_box):
    user = await make_user()
    # Microsoft never says an address is verified.
    profile_box["profile"] = Profile("ms-" + user.email, user.email, False, None, None)
    r = await sign_in(client, "microsoft")
    path, q = query(r)
    assert path == "/login" and "already exists" in q["err"] and "Account settings" in q["err"]
    assert "sid" not in r.cookies
    assert await identities(user.id) == []


async def test_missing_email(client, profile_box):
    profile_box["profile"] = Profile("gh-noemail-" + unique_email(), None, False, None, None)
    path, q = query(await sign_in(client, "github"))
    assert path == "/login" and "didn't share an email" in q["err"]


async def test_link_mode(user_client, profile_box):
    c, user = user_client
    profile_box["profile"] = Profile("gh-link-" + user.email, "other@example.test", False, None, None)
    path, q = query(await sign_in(c, "github", mode="link"))
    assert path == "/dashboard/account" and q["msg"] == "GitHub sign-in connected."
    assert [i.provider for i in await identities(user.id)] == ["github"]

    # A second, different GitHub identity is refused.
    profile_box["profile"] = Profile("gh-link2-" + user.email, None, False, None, None)
    path, q = query(await sign_in(c, "github", mode="link"))
    assert path == "/dashboard/account" and "different GitHub login" in q["err"]


async def test_link_mode_identity_owned_by_someone_else(user_client, client, profile_box):
    email = unique_email("owner")
    profile_box["profile"] = Profile("gh-owned-" + email, email, True, None, None)
    await sign_in(client, "github")  # creates the owner
    c, _ = user_client
    path, q = query(await sign_in(c, "github", mode="link"))
    assert path == "/dashboard/account" and "already used by another venxr account" in q["err"]


async def test_link_mode_requires_login(client):
    r = await client.get("/auth/github/start", params={"mode": "link"})
    path, q = query(r)
    assert path == "/login" and q["next"] == "/dashboard/account"


async def test_state_mismatch_and_cancel(client, profile_box):
    await client.get("/auth/github/start")
    path, q = query(await client.get("/auth/github/callback", params={"code": "the-code", "state": "forged"}))
    assert path == "/login" and "expired" in q["err"]

    start = await client.get("/auth/github/start")
    state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
    r = await client.get("/auth/github/callback", params={"error": "access_denied", "state": state})
    assert query(r) == ("/login", {"err": "Sign-in was cancelled."})


async def test_suspended_user_cannot_sign_in(client, profile_box):
    from app.core.middleware import utcnow

    user = await make_user(suspended_at=utcnow())
    profile_box["profile"] = Profile("g-susp-" + user.email, user.email, True, None, None)
    path, q = query(await sign_in(client, "google"))
    assert path == "/login" and "suspended" in q["err"]


async def test_unlink_last_method_protection(client, profile_box):
    email = unique_email("only")
    profile_box["profile"] = Profile("gh-only-" + email, email, True, None, None)
    r = await sign_in(client, "github")
    client.cookies.set("sid", r.cookies["sid"])
    r = await client.delete("/api/v1/account/identities/github")
    assert r.status_code == 409 and "only way to sign in" in r.json()["error"]["message"]
    assert (await client.delete("/api/v1/account/identities/google")).status_code == 404

    assert (await client.post("/api/v1/account/password", json={"password": "now-has-one-1"})).status_code == 204
    assert (await client.delete("/api/v1/account/identities/github")).status_code == 204


def test_enabled_providers_order():
    assert [p["id"] for p in social.enabled_providers()] == ["google", "github", "microsoft"]
