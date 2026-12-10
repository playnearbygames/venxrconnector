"""Account settings API: profile, password, sessions, deletion."""

from __future__ import annotations

import uuid
from datetime import timedelta

from app.core.database import sessionmaker
from app.core.middleware import utcnow
from app.db.models import AuthIdentity, Subscription, User
from app.services import sessions

API = "/api/v1/account"


async def extra_session(user_id) -> str:
    async with sessionmaker()() as db:
        raw = await sessions.create_session(db, user_id)
        await db.commit()
    return raw


async def test_get_account(user_client):
    c, user = user_client
    async with sessionmaker()() as db:
        db.add(AuthIdentity(user_id=user.id, provider="github", provider_user_id=f"gh-{uuid.uuid4()}", email="x@y.z"))
        await db.commit()
    r = await c.get(API)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["user"]["email"] == user.email and body["user"]["hasPassword"] is True
    assert body["identities"][0]["provider"] == "github" and "createdAt" in body["identities"][0]
    assert isinstance(body["providers"], list) and body["sessions"] >= 1


async def test_change_password_signs_out_other_sessions(user_client, client):
    c, user = user_client
    other = await extra_session(user.id)
    r = await c.post(f"{API}/password", json={"current": "wrong-one", "password": "new-password-1"})
    assert r.status_code == 400 and r.json()["error"]["message"] == "Your current password is wrong."
    r = await c.post(f"{API}/password", json={"password": "new-password-1"})
    assert r.status_code == 400  # current is required when a password exists
    r = await c.post(f"{API}/password", json={"current": "test-pass-123", "password": "short"})
    assert r.status_code == 422

    r = await c.post(f"{API}/password", json={"current": "test-pass-123", "password": "new-password-1"})
    assert r.status_code == 204
    assert (await c.get("/api/v1/auth/me")).status_code == 200  # this browser stays signed in
    client.cookies.set("sid", other)
    assert (await client.get("/api/v1/auth/me")).status_code == 401
    r = await client.post("/api/v1/auth/login", json={"email": user.email, "password": "new-password-1"})
    assert r.status_code == 200


async def test_revoke_other_sessions(user_client):
    c, user = user_client
    await extra_session(user.id)
    await extra_session(user.id)
    r = await c.post(f"{API}/sessions/revoke-others")
    assert r.status_code == 200 and r.json() == {"revoked": 2}
    assert (await c.get("/api/v1/auth/me")).status_code == 200


async def test_delete_blocked_by_active_subscription(user_client):
    c, user = user_client
    async with sessionmaker()() as db:
        db.add(
            Subscription(
                user_id=user.id,
                provider="dodo",
                provider_subscription_id=f"sub_{uuid.uuid4().hex}",
                plan="pro",
                status="active",
                current_period_end=utcnow() + timedelta(days=20),
            )
        )
        await db.commit()
    r = await c.delete(API)
    assert r.status_code == 409 and "Cancel your subscription" in r.json()["error"]["message"]


async def test_delete_account(user_client):
    c, user = user_client
    async with sessionmaker()() as db:  # a comp plan doesn't block deletion
        db.add(
            Subscription(
                user_id=user.id,
                provider="manual",
                provider_subscription_id=f"comp_{uuid.uuid4().hex}",
                plan="pro",
                status="active",
                current_period_end=utcnow() + timedelta(days=20),
            )
        )
        await db.commit()
    r = await c.delete(API)
    assert r.status_code == 204
    assert 'sid=""' in r.headers["set-cookie"] or "max-age=0" in r.headers["set-cookie"].lower()
    async with sessionmaker()() as db:
        assert await db.get(User, user.id) is None
    assert (await c.get("/api/v1/auth/me")).status_code == 401


async def test_account_requires_login(client):
    assert (await client.get(API)).status_code == 401
    assert (await client.delete(API)).status_code == 401
