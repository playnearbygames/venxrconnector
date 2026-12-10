"""Every admin action: effect, audit row, super-admin rules, self-protection, delete safeguards."""

from __future__ import annotations

import uuid

from app.core.ratelimit import POLICIES
from tests.conftest import make_user
from tests.test_admin import signed_in
from tests.test_billing import add_sub
from tests.test_dashboard import add_connection, add_oauth_app, sql


async def act(c, target_id, action: str, **body):
    r = await c.post(f"/api/v1/admin/users/{target_id}/actions", json={"action": action, **body})
    return r.status_code, (r.json().get("message") or r.json().get("error", {}).get("message"))


async def audit(target_id: uuid.UUID) -> list[dict]:
    return await sql(
        "select admin_email, action, details from admin_actions where target_user_id = :t order by id", t=target_id
    )


async def test_comp_plan_and_remove(admin_client):
    c, admin = admin_client
    t = await make_user()
    assert await act(c, t.id, "comp_plan", plan="free", months="3") == (400, "Pick Starter, Pro or Agency.")
    assert await act(c, t.id, "comp_plan", plan="pro", months="2") == (400, "Pick how long the free plan lasts.")
    assert await act(c, t.id, "comp_plan", plan="pro", months=3, reason="Partner") == (
        200,
        f"{t.email} now has Pro for free for 3 months.",
    )
    assert await act(c, t.id, "comp_plan", plan="agency", months="forever") == (
        200,
        f"{t.email} now has Agency for free.",
    )
    subs = await sql(
        "select plan, status, current_period_end from subscriptions where user_id = :u order by created_at", u=t.id
    )
    assert [(s["plan"], s["status"]) for s in subs] == [("pro", "canceled"), ("agency", "active")]
    assert subs[1]["current_period_end"] is None
    assert await act(c, t.id, "remove_comp") == (200, f"Free plan removed from {t.email}.")
    assert await act(c, t.id, "remove_comp") == (400, "This user has no free plan to remove.")
    rows = await audit(t.id)
    assert [r["action"] for r in rows] == ["comp_plan", "comp_plan", "remove_comp"]
    assert rows[0]["admin_email"] == admin.email and rows[0]["details"] == {
        "plan": "pro",
        "months": 3,
        "reason": "Partner",
    }


async def test_suspend_signs_out_and_unsuspend(admin_client, app):
    c, _ = admin_client
    t = await make_user()
    async with signed_in(app, t) as tc:
        assert (await tc.get("/api/v1/billing")).status_code == 200  # session cached now
        assert await act(c, t.id, "suspend") == (400, "Add a reason for the suspension. It is kept in the audit log.")
        status, msg = await act(c, t.id, "suspend", reason="Abuse")
        assert status == 200 and "is suspended" in msg
        assert (await tc.get("/api/v1/billing")).status_code == 401  # cache dropped immediately
    assert await sql("select id_hash from sessions where user_id = :u", u=t.id) == []
    assert (await sql("select suspended_reason from users where id = :u", u=t.id))[0]["suspended_reason"] == "Abuse"
    status, _ = await act(c, t.id, "unsuspend")
    assert status == 200
    assert await act(c, t.id, "unsuspend") == (400, "This account is not suspended.")
    assert [r["action"] for r in await audit(t.id)] == ["suspend", "unsuspend"]


async def test_sign_out(admin_client, app):
    c, _ = admin_client
    t = await make_user()
    async with signed_in(app, t) as tc:
        assert (await tc.get("/api/v1/billing")).status_code == 200
        assert await act(c, t.id, "sign_out") == (200, f"Signed {t.email} out of 1 session.")
        assert (await tc.get("/api/v1/billing")).status_code == 401
    assert (await audit(t.id))[0]["details"] == {"sessions": 1}


async def test_revoke_ai_access_and_app(admin_client):
    c, _ = admin_client
    t = await make_user()
    client_id = await add_oauth_app(t.id, name="ChatGPT")
    await add_oauth_app(t.id)
    await sql("insert into mcp_tokens(user_id, token_hash, token_enc) values (:u, :h, 'x')", u=t.id, h=uuid.uuid4().hex)
    assert await act(c, t.id, "revoke_app", clientId=client_id) == (200, f"Revoked ChatGPT for {t.email}.")
    status, msg = await act(c, t.id, "revoke_ai_access")
    assert status == 200 and msg.startswith("Revoked 1 OAuth token and 1 private link.")
    live = await sql(
        """select (select count(*) from oauth_tokens where user_id = :u and revoked_at is null)::int as o,
                               (select count(*) from mcp_tokens where user_id = :u and revoked_at is null)::int as m""",
        u=t.id,
    )
    assert live == [{"o": 0, "m": 0}]
    details = [r["details"] for r in await audit(t.id)]
    assert details[0]["client_name"] == "ChatGPT" and details[1] == {"oauth_tokens": 1, "private_links": 1}


async def test_disconnect_platform(admin_client):
    c, _ = admin_client
    t = await make_user()
    await add_connection(t.id)
    assert await act(c, t.id, "disconnect_platform", platform="tiktok") == (400, "Unknown platform.")
    assert await act(c, t.id, "disconnect_platform", platform="meta") == (
        200,
        f"Disconnected Meta Ads for {t.email}. Stored tokens were deleted.",
    )
    assert await act(c, t.id, "disconnect_platform", platform="meta") == (400, "That platform is not connected.")


async def test_roles_super_admin_only(admin_client, app):
    c, admin = admin_client
    t = await make_user()
    assert await act(c, t.id, "make_admin") == (200, f"{t.email} is now an admin.")
    assert (await sql("select is_admin from users where id = :u", u=t.id))[0]["is_admin"] is True

    # t is now a regular admin: no role changes, no deletion, nothing destructive on a super admin
    other = await make_user()
    async with signed_in(app, t) as tc:
        assert (await tc.get("/api/v1/admin/overview")).status_code == 200
        for action in ("make_admin", "remove_admin"):
            assert await act(tc, other.id, action) == (400, "Only a super admin (listed in ADMIN_EMAILS) can do that.")
        assert await act(tc, other.id, "delete_user", confirm=other.email) == (
            400,
            "Only a super admin (listed in ADMIN_EMAILS) can do that.",
        )
        for action, extra in (
            ("suspend", {"reason": "x"}),
            ("sign_out", {}),
            ("revoke_ai_access", {}),
            ("disconnect_platform", {"platform": "meta"}),
            ("revoke_app", {"clientId": "c"}),
        ):
            assert await act(tc, admin.id, action, **extra) == (
                400,
                "That user is a super admin. Remove them from ADMIN_EMAILS first.",
            )
        assert (await act(tc, other.id, "comp_plan", plan="starter", months="1"))[0] == 200

    assert await act(c, t.id, "remove_admin") == (
        200,
        f"{t.email} is no longer an admin (unless listed in ADMIN_EMAILS).",
    )
    async with signed_in(app, t, ip="127.0.0.10") as tc:
        assert (await tc.get("/api/v1/admin/overview")).status_code == 404


async def test_self_protection(admin_client):
    c, admin = admin_client
    for action, extra in (
        ("suspend", {"reason": "x"}),
        ("remove_admin", {}),
        ("delete_user", {"confirm": admin.email}),
        ("revoke_ai_access", {}),
        ("sign_out", {}),
    ):
        assert await act(c, admin.id, action, **extra) == (
            400,
            "You can't do that to your own account from the admin panel.",
        )


async def test_delete_user(admin_client):
    c, _ = admin_client
    t = await make_user()
    assert await act(c, t.id, "delete_user", confirm="wrong@example.test") == (
        400,
        "Type the user’s email exactly to confirm the deletion.",
    )
    sid = await add_sub(t.id, provider="dodo", plan="pro")
    status, msg = await act(c, t.id, "delete_user", confirm=t.email.upper())
    assert status == 400 and "active paid subscription" in msg
    await sql("update subscriptions set cancel_at_period_end = true where provider_subscription_id = :s", s=sid)
    assert await act(c, t.id, "delete_user", confirm=t.email) == (200, f"Deleted {t.email} and all their data.")
    assert await sql("select id from users where id = :u", u=t.id) == []
    row = await sql(
        "select target_user_id, target_email, details from admin_actions "
        "where action = 'delete_user' and target_email = :e",
        e=t.email,
    )
    assert row == [{"target_user_id": None, "target_email": t.email, "details": {"email": t.email}}]


async def test_unknown_target_and_validation(admin_client):
    c, _ = admin_client
    assert (await act(c, uuid.uuid4(), "sign_out"))[0] == 404
    assert (await act(c, "nope", "sign_out"))[0] == 404
    r = await c.post(f"/api/v1/admin/users/{uuid.uuid4()}/actions", json={"action": "drop_tables"})
    assert r.status_code == 422


async def test_action_rate_limit(admin_client):
    c, _ = admin_client
    t = await make_user()
    limit = POLICIES["admin_action"].limit
    codes = [(await act(c, t.id, "sign_out"))[0] for _ in range(limit + 1)]
    assert set(codes[:limit]) == {200} and codes[-1] == 429
