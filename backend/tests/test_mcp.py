"""MCP endpoint: authentication, protocol, tools, plan enforcement, reconnect handling and tracing."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text

from app.core import ratelimit
from app.core.config import get_settings
from app.core.database import sessionmaker
from app.core.middleware import utcnow
from app.core.security import encrypt
from app.db.models import Connection, OAuthClient, ToolCall
from app.mcp import oauth_provider, tools_client
from app.mcp.tools_client import ToolOutcome
from app.metering import recorder
from app.services import mcp_links
from tests.conftest import make_user

FAKE_TOOLS = [
    {
        "name": "meta_get_ad_accounts",
        "description": "List ad accounts",
        "inputSchema": {"type": "object"},
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "meta_update_campaign",
        "description": "Update",
        "inputSchema": {"type": "object"},
        "annotations": {"readOnlyHint": False},
    },
]


@pytest.fixture
def tools(monkeypatch) -> dict:
    """Meta tool service with FAKE_TOOLS; set state["outcome"] to control tools/call."""
    state: dict = {"calls": [], "available": True}
    monkeypatch.setattr(get_settings(), "enable_google", False)

    async def list_tools(platform):
        return FAKE_TOOLS if platform == "meta" and state["available"] else None

    async def call_tool(platform, name, args, token):
        state["calls"].append((platform, name, args, token))
        return state.get("outcome") or ToolOutcome(
            {"content": [{"type": "text", "text": '{"success": true, "data": [1, 2]}'}]},
            None,
            False,
            [{"method": "GET", "path": "/me/adaccounts", "status": 200}],
        )

    monkeypatch.setattr(tools_client, "list_tools", list_tools)
    monkeypatch.setattr(tools_client, "call_tool", call_tool)
    return state


async def link_for(user) -> str:
    async with sessionmaker()() as db:
        secret = await mcp_links.get_or_create_secret(db, user.id)
        await db.commit()
    return secret


async def connect_meta(user, accounts: list[str] | None = None, **fields) -> None:
    async with sessionmaker()() as db:
        db.add(
            Connection(
                user_id=user.id,
                platform="meta",
                access_token_enc=encrypt("EAA-user-token"),
                metadata_={"ad_accounts": [{"id": f"act_{a}", "name": a} for a in accounts or []]},
                **fields,
            )
        )
        await db.commit()


def rpc(method: str, params: dict | None = None, msg_id: int = 1) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params or {}}


async def traces(user_id) -> list[ToolCall]:
    await recorder.flush()
    async with sessionmaker()() as db:
        return list(
            (await db.execute(select(ToolCall).where(ToolCall.user_id == user_id).order_by(ToolCall.id))).scalars()
        )


# ---------------- Authentication and transport ----------------


async def test_no_credentials_401_with_resource_metadata(client):
    r = await client.post("/mcp", json=rpc("initialize"))
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == (
        'Bearer resource_metadata="http://testserver/.well-known/oauth-protected-resource/mcp"'
    )
    assert r.headers["access-control-allow-origin"] == "*"
    assert r.json()["error"]["message"].startswith("Sign in required")


async def test_invalid_credentials(client):
    r = await client.post("/mcp/vxr_not-a-real-secret", json=rpc("ping"))
    assert r.status_code == 401 and "Invalid or revoked MCP link" in r.json()["error"]["message"]
    r = await client.post("/mcp", json=rpc("ping"), headers={"Authorization": "Bearer vxa_nope"})
    assert r.status_code == 401 and 'error="invalid_token"' in r.headers["www-authenticate"]


async def test_get_delete_options(client):
    assert (await client.get("/mcp")).status_code == 405
    assert (await client.delete("/mcp/vxr_x")).status_code == 405
    r = await client.options("/mcp")
    assert r.status_code == 204 and "Authorization" in r.headers["access-control-allow-headers"]


async def test_initialize_and_version_negotiation(client, tools):
    secret = await link_for(await make_user())
    r = await client.post(
        f"/mcp/{secret}",
        json=rpc(
            "initialize",
            {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
        ),
    )
    assert r.status_code == 200, r.text
    result = r.json()["result"]
    assert result["protocolVersion"] == "2025-06-18" and "tools" in result["capabilities"]
    assert result["serverInfo"]["name"] == "venxr-ads"
    r = await client.post(f"/mcp/{secret}", json=rpc("initialize", {"protocolVersion": "1999-01-01"}))
    assert r.json()["result"]["protocolVersion"] == "2025-11-25"

    r = await client.post(f"/mcp/{secret}", json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert r.status_code == 202 and r.content == b""
    r = await client.post(f"/mcp/{secret}", json=rpc("ping"))
    assert r.json() == {"jsonrpc": "2.0", "id": 1, "result": {}}
    r = await client.post(f"/mcp/{secret}", json=rpc("resources/list"))
    assert r.json()["error"]["code"] == -32601
    r = await client.post(f"/mcp/{secret}", content=b"{not json", headers={"content-type": "application/json"})
    assert r.status_code == 400 and r.json()["error"]["code"] == -32700
    r = await client.post(f"/mcp/{secret}", json=rpc("ping"), headers={"mcp-protocol-version": "1990-01-01"})
    assert r.status_code == 400


async def test_link_secret_as_bearer_and_tools_list(client, tools):
    secret = await link_for(await make_user())
    r = await client.post("/mcp", json=rpc("tools/list"), headers={"Authorization": f"Bearer {secret}"})
    assert r.status_code == 200
    assert [t["name"] for t in r.json()["result"]["tools"]] == ["meta_get_ad_accounts", "meta_update_campaign"]


async def test_fallback_tool_when_service_down(client, tools):
    tools["available"] = False
    user = await make_user()
    secret = await link_for(user)
    r = await client.post(f"/mcp/{secret}", json=rpc("tools/list"))
    names = [t["name"] for t in r.json()["result"]["tools"]]
    assert names == ["meta_get_campaigns"]
    r = await client.post(f"/mcp/{secret}", json=rpc("tools/call", {"name": "meta_get_campaigns", "arguments": {}}))
    result = r.json()["result"]
    assert result["isError"] and "Meta Ads is not connected" in result["content"][0]["text"]
    r = await client.post(f"/mcp/{secret}", json=rpc("tools/call", {"name": "meta_update_campaign", "arguments": {}}))
    assert "temporarily unavailable" in r.json()["result"]["content"][0]["text"]


async def test_suspended_user_rejected(client):
    user = await make_user()
    secret = await link_for(user)
    async with sessionmaker()() as db:
        await db.execute(text("update users set suspended_at = now() where id = :id"), {"id": user.id})
        await db.commit()
    r = await client.post(f"/mcp/{secret}", json=rpc("ping"))
    assert r.status_code == 403 and "suspended" in r.json()["error"]["message"]


async def test_rate_limit_per_credential(client, monkeypatch):
    monkeypatch.setitem(ratelimit.POLICIES, "mcp", ratelimit.Policy(2, 60))
    secret = await link_for(await make_user())
    codes = [(await client.post(f"/mcp/{secret}", json=rpc("ping"))).status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    r = await client.post(f"/mcp/{secret}", json=rpc("ping"))
    assert r.json()["jsonrpc"] == "2.0" and "Too many requests" in r.json()["error"]["message"]
    assert "retry-after" in r.headers


# ---------------- Tool calls ----------------


async def test_tool_call_happy_path_is_traced(client, tools):
    user = await make_user()
    await connect_meta(user, ["111"])
    secret = await link_for(user)
    args = {"ad_account_id": "act_111", "access_token": "EAAsecretsecretsecretsecret123", "blob": "x" * 600}
    r = await client.post(
        f"/mcp/{secret}",
        json=rpc("tools/call", {"name": "meta_get_ad_accounts", "arguments": args}),
        headers={"user-agent": "claude-test/1.0"},
    )
    assert r.status_code == 200, r.text
    result = r.json()["result"]
    assert not result.get("isError") and '"data": [1, 2]' in result["content"][0]["text"]
    assert tools["calls"][0][0:2] == ("meta", "meta_get_ad_accounts") and tools["calls"][0][3] == "EAA-user-token"

    [row] = await traces(user.id)
    assert row.status == "success" and row.auth_kind == "link" and row.mcp_token_id is not None
    assert row.platform == "meta" and row.tool_name == "meta_get_ad_accounts" and row.account_id == "111"
    assert row.arguments["access_token"] == "***redacted***" and "[600 chars]" in row.arguments["blob"]
    assert row.response_body == {"success": True, "data": [1, 2]} and row.response_bytes > 0
    assert row.upstream_calls[0]["path"] == "/me/adaccounts"
    assert row.client_user_agent == "claude-test/1.0" and row.request_id and row.duration_ms is not None


async def test_blocked_by_monthly_quota(client, tools):
    user = await make_user()
    await connect_meta(user, ["1"])
    secret = await link_for(user)
    async with sessionmaker()() as db:  # the free plan includes 50 calls
        await db.execute(
            text(
                "insert into tool_calls(user_id, tool_name, status, billable) "
                "select :u, 'meta_x', 'success', true from generate_series(1, 50)"
            ),
            {"u": user.id},
        )
        await db.commit()
    r = await client.post(f"/mcp/{secret}", json=rpc("tools/call", {"name": "meta_get_ad_accounts", "arguments": {}}))
    result = r.json()["result"]
    assert result["isError"] and result["content"][0]["text"].startswith("Monthly limit reached: Free plan includes 50")
    assert tools["calls"] == []
    rows = await traces(user.id)
    assert rows[-1].status == "blocked" and rows[-1].billable is False


async def test_blocked_by_disabled_ad_account(client, tools):
    user = await make_user()
    await connect_meta(user, ["1", "2"])  # free plan: only the first account is enabled
    secret = await link_for(user)
    call = rpc("tools/call", {"name": "meta_get_ad_accounts", "arguments": {"ad_account_id": "act_2"}})
    result = (await client.post(f"/mcp/{secret}", json=call)).json()["result"]
    assert result["isError"] and "Ad account 2 is not enabled for AI access" in result["content"][0]["text"]
    assert tools["calls"] == []
    assert (await traces(user.id))[-1].status == "blocked"


async def test_reconnect_marks_connection(client, tools):
    user = await make_user()
    await connect_meta(user)
    secret = await link_for(user)
    tools["outcome"] = ToolOutcome(
        {"content": [{"type": "text", "text": "{}"}]}, "Meta API error 190: expired", True, None
    )
    call = rpc("tools/call", {"name": "meta_get_ad_accounts", "arguments": {}})
    result = (await client.post(f"/mcp/{secret}", json=call)).json()["result"]
    assert result["isError"] and "needs to be reconnected" in result["content"][0]["text"]
    async with sessionmaker()() as db:
        conn = (await db.execute(select(Connection).where(Connection.user_id == user.id))).scalar_one()
    assert conn.status == "needs_reconnect" and "190" in conn.last_error
    assert (await traces(user.id))[-1].status == "error"

    # Next call: no tool call, the model is told to ask for a reconnect.
    result = (await client.post(f"/mcp/{secret}", json=call)).json()["result"]
    assert "expired or was revoked" in result["content"][0]["text"]


async def test_expired_meta_token(client, tools):
    user = await make_user()
    await connect_meta(user, token_expires_at=datetime.now(UTC) - timedelta(days=1))
    secret = await link_for(user)
    call = rpc("tools/call", {"name": "meta_get_ad_accounts", "arguments": {}})
    result = (await client.post(f"/mcp/{secret}", json=call)).json()["result"]
    assert "The Meta connection expired" in result["content"][0]["text"] and tools["calls"] == []


async def test_oauth_bearer_auth_is_traced(client, tools):
    user = await make_user()
    await connect_meta(user)
    client_id = f"client-{uuid.uuid4()}"
    async with sessionmaker()() as db:
        db.add(
            OAuthClient(client_id=client_id, info={"client_name": "Claude", "redirect_uris": ["https://claude.ai/cb"]})
        )
        await db.flush()
        tokens = await oauth_provider._issue_tokens(db, client_id, user.id, "ads", None)
        await db.commit()
    headers = {"Authorization": f"Bearer {tokens.access_token}"}
    r = await client.post(
        "/mcp", json=rpc("tools/call", {"name": "meta_get_ad_accounts", "arguments": {}}), headers=headers
    )
    assert r.status_code == 200 and not r.json()["result"].get("isError")
    [row] = await traces(user.id)
    assert row.auth_kind == "oauth" and row.oauth_token_id is not None and row.oauth_client == "Claude"
    # A refresh token is never accepted as a bearer.
    r = await client.post("/mcp", json=rpc("ping"), headers={"Authorization": f"Bearer {tokens.refresh_token}"})
    assert r.status_code == 401


async def test_batch_request(client, tools):
    secret = await link_for(await make_user())
    batch = [
        rpc("ping", msg_id=1),
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        rpc("tools/list", msg_id=2),
    ]
    r = await client.post(f"/mcp/{secret}", json=batch)
    assert [m["id"] for m in r.json()] == [1, 2]


async def test_trace_writer_last_used(client):
    user = await make_user()
    secret = await link_for(user)
    await client.post(f"/mcp/{secret}", json=rpc("ping"))
    await recorder.flush()
    async with sessionmaker()() as db:
        used = (
            await db.execute(text("select last_used_at from mcp_tokens where user_id = :u"), {"u": user.id})
        ).scalar()
    assert used is not None and used <= utcnow()
