"""Email + password auth API: sign-up, log-in, log-out, forgot/reset, verify, rate limits."""

from __future__ import annotations

import re

import httpx
import pytest
from sqlalchemy import func, select, update

from app.core.database import sessionmaker
from app.core.middleware import utcnow
from app.db.models import EmailToken, Session, User
from app.services import email as email_service
from tests.conftest import CSRF, make_user, unique_email

API = "/api/v1/auth"


@pytest.fixture
def outbox(monkeypatch) -> list[dict]:
    """Captures emails instead of sending them."""
    sent: list[dict] = []

    async def fake_send(to, subject, lines, button=None):
        sent.append({"to": to, "subject": subject, "lines": lines, "button": button})

    monkeypatch.setattr(email_service, "send_email", fake_send)
    monkeypatch.setattr("app.services.auth.send_email", fake_send)
    monkeypatch.setattr("app.api.routes.auth.send_email", fake_send)
    return sent


def link_token(mail: dict) -> str:
    match = re.search(r"token=([\w-]+)", mail["button"][1])
    assert match, mail
    return match.group(1)


async def session_count(user_id) -> int:
    async with sessionmaker()() as db:
        return (
            await db.execute(select(func.count()).select_from(Session).where(Session.user_id == user_id))
        ).scalar_one()


async def test_signup_logs_in_and_sends_confirmation(client: httpx.AsyncClient, outbox):
    email = unique_email("signup")
    r = await client.post(f"{API}/signup", json={"email": email.upper(), "password": "long-enough-1"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["email"] == email and body["hasPassword"] and not body["emailVerified"]
    assert {"id", "name", "avatarUrl", "isAdmin", "isSuperAdmin", "createdAt"} <= body.keys()
    assert "sid" in r.cookies
    assert outbox and outbox[0]["to"] == email and "/verify?token=" in outbox[0]["button"][1]
    me = await client.get(f"{API}/me")
    assert me.status_code == 200 and me.json()["email"] == email


async def test_signup_validation_and_existing_account(client: httpx.AsyncClient, outbox):
    r = await client.post(f"{API}/signup", json={"email": unique_email(), "password": "short"})
    assert r.status_code == 422 and "8 characters" in r.json()["error"]["message"]
    r = await client.post(f"{API}/signup", json={"email": "not-an-email", "password": "long-enough-1"})
    assert r.status_code == 400 and r.json()["error"]["message"] == "Enter a valid email address."
    r = await client.post(f"{API}/signup", json={"email": unique_email(), "password": "x" * 201})
    assert r.status_code == 422

    user = await make_user()
    r = await client.post(f"{API}/signup", json={"email": user.email, "password": "long-enough-1"})
    assert r.status_code == 409 and "Log in instead." in r.json()["error"]["message"]
    social = await make_user(password=None)
    r = await client.post(f"{API}/signup", json={"email": social.email, "password": "long-enough-1"})
    assert r.status_code == 409 and "Google, GitHub" in r.json()["error"]["message"]


async def test_login_logout_and_session_rotation(client: httpx.AsyncClient):
    user = await make_user()
    r = await client.post(f"{API}/login", json={"email": user.email, "password": "test-pass-123"})
    assert r.status_code == 200, r.text
    first = r.cookies["sid"]
    r = await client.post(f"{API}/login", json={"email": user.email, "password": "test-pass-123"})
    assert r.status_code == 200 and r.cookies["sid"] != first
    assert await session_count(user.id) == 1  # the previous session was rotated out

    r = await client.post(f"{API}/logout")
    assert r.status_code == 204
    assert await session_count(user.id) == 0
    client.cookies.clear()
    assert (await client.get(f"{API}/me")).status_code == 401


async def test_login_failures(client: httpx.AsyncClient):
    user = await make_user()
    r = await client.post(f"{API}/login", json={"email": user.email, "password": "wrong-password"})
    assert r.status_code == 401 and r.json()["error"]["message"] == "Wrong email or password."
    r = await client.post(f"{API}/login", json={"email": unique_email(), "password": "whatever-123"})
    assert r.status_code == 401 and r.json()["error"]["message"] == "Wrong email or password."

    social = await make_user(password=None)
    r = await client.post(f"{API}/login", json={"email": social.email, "password": "whatever-123"})
    assert r.status_code == 400 and "signs in with Google" in r.json()["error"]["message"]

    suspended = await make_user(suspended_at=utcnow(), suspended_reason="test")
    r = await client.post(f"{API}/login", json={"email": suspended.email, "password": "test-pass-123"})
    assert r.status_code == 403 and "suspended" in r.json()["error"]["message"]
    assert "sid" not in r.cookies


async def test_login_rate_limit(client: httpx.AsyncClient):
    body = {"email": unique_email(), "password": "wrong-password"}
    codes = [(await client.post(f"{API}/login", json=body)).status_code for _ in range(21)]
    assert codes[:20] == [401] * 20
    assert codes[20] == 429
    r = await client.post(f"{API}/login", json=body)
    assert r.json()["error"]["message"] == "Too many attempts. Try again in 15 minutes."


async def test_forgot_does_not_enumerate(client: httpx.AsyncClient, outbox):
    user = await make_user()
    r1 = await client.post(f"{API}/forgot", json={"email": user.email})
    r2 = await client.post(f"{API}/forgot", json={"email": unique_email("nobody")})
    assert r1.status_code == r2.status_code == 204
    assert r1.content == r2.content == b""
    assert len(outbox) == 1 and outbox[0]["to"] == user.email and "/reset?token=" in outbox[0]["button"][1]


async def test_reset_flow_single_use_and_signs_out_everywhere(client: httpx.AsyncClient, user_client, outbox):
    other, user = user_client  # an existing signed-in browser
    await client.post(f"{API}/forgot", json={"email": user.email})
    token = link_token(outbox[-1])

    peek = await client.get(f"{API}/reset/{token}")
    assert peek.status_code == 200 and peek.json() == {"email": user.email}

    r = await client.post(f"{API}/reset", json={"token": token, "password": "brand-new-pass"})
    assert r.status_code == 200, r.text
    assert r.json()["emailVerified"] is True and "sid" in r.cookies
    assert (await other.get(f"{API}/me")).status_code == 401  # the old browser was signed out
    assert await session_count(user.id) == 1

    again = await client.post(f"{API}/reset", json={"token": token, "password": "another-pass-1"})
    assert again.status_code == 410
    assert (await client.get(f"{API}/reset/{token}")).status_code == 410

    login = await client.post(f"{API}/login", json={"email": user.email, "password": "brand-new-pass"})
    assert login.status_code == 200


async def test_only_newest_reset_link_works(client: httpx.AsyncClient, outbox):
    user = await make_user()
    await client.post(f"{API}/forgot", json={"email": user.email})
    await client.post(f"{API}/forgot", json={"email": user.email})
    old, new = link_token(outbox[0]), link_token(outbox[1])
    assert (await client.get(f"{API}/reset/{old}")).status_code == 410
    assert (await client.get(f"{API}/reset/{new}")).status_code == 200


async def test_expired_reset_link(client: httpx.AsyncClient, outbox):
    user = await make_user()
    await client.post(f"{API}/forgot", json={"email": user.email})
    async with sessionmaker()() as db:
        await db.execute(update(EmailToken).where(EmailToken.user_id == user.id).values(expires_at=utcnow()))
        await db.commit()
    assert (await client.get(f"{API}/reset/{link_token(outbox[0])}")).status_code == 410


async def test_verify_and_resend(user_client, outbox):
    c, user = user_client
    r = await c.post(f"{API}/verify/resend")
    assert r.status_code == 204 and outbox and outbox[-1]["to"] == user.email
    token = link_token(outbox[-1])
    r = await c.post(f"{API}/verify", json={"token": token})
    assert r.status_code == 204
    async with sessionmaker()() as db:
        assert (await db.get(User, user.id)).email_verified_at is not None
    assert (await c.post(f"{API}/verify", json={"token": token})).status_code == 410

    count = len(outbox)
    assert (await c.post(f"{API}/verify/resend")).status_code == 204
    assert len(outbox) == count  # already confirmed: nothing sent


async def test_verify_resend_requires_login(client: httpx.AsyncClient):
    assert (await client.post(f"{API}/verify/resend")).status_code == 401


async def test_csrf_header_required(client: httpx.AsyncClient):
    r = await client.post(
        f"{API}/login", json={"email": "a@b.c", "password": "x"}, headers={**CSRF, "X-Requested-With": ""}
    )
    assert r.status_code == 403
