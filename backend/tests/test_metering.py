"""Metering (app/metering): every tool call is logged once and counted for billing, whatever its platform.

The catalogue tests read the tools from the source of every tool service (Meta, Google Ads and each connector in
tools/connectors), so a tool or connector added later is covered without touching this file.
"""

from __future__ import annotations

import dataclasses
import json
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.core import ratelimit
from app.core.config import get_settings
from app.core.database import sessionmaker
from app.core.security import encrypt
from app.db.models import ToolCall
from app.mcp import connectors_client, tools_client
from app.mcp.calls import McpContext
from app.mcp.tools_client import ToolOutcome
from app.metering import meter, quota, recorder
from app.metering.recorder import CallRecorder
from app.services import usage
from app.services.plans import plan as plan_named
from app.services.platforms.registry import SPECS
from tests.conftest import make_user
from tests.test_connectors import connect_platform
from tests.test_mcp import connect_meta, link_for, rpc, traces

TOOLS = Path(__file__).resolve().parents[1] / "tools"

_LIST = """
import asyncio, json, sys
sys.path.insert(0, sys.argv[1])
if sys.argv[2] == "connectors":
    import host
    out = {}
    for platform, c in host.connectors().items():
        out[platform] = [t.name for t in asyncio.run(c.mcp.list_tools())]
else:
    import server
    out = {sys.argv[2]: [t.name for t in asyncio.run(server.mcp.list_tools())]}
print(json.dumps(out))
"""


def _list(folder: str, label: str) -> dict[str, list[str]]:
    run = subprocess.run(
        [sys.executable, "-c", _LIST, str(TOOLS / folder), label],
        capture_output=True,
        text=True,
        check=True,
        cwd=TOOLS / folder,
        env={"MCP_INTERNAL_KEY": "test", "PATH": "/usr/bin:/bin"},
    )
    return json.loads(run.stdout.strip().splitlines()[-1])


@pytest.fixture(scope="module")
def every_tool() -> dict[str, list[str]]:
    """{platform: [the service's own tool names]} for every tool service, read from its source."""
    return {**_list("meta_tools", "meta"), **_list("google_tools", "google"), **_list("connectors", "connectors")}


@pytest.fixture
def services(monkeypatch, every_tool) -> dict:
    """Fake tool services answering with the real tool lists; every call succeeds."""
    state: dict = {"calls": 0}
    monkeypatch.setattr(get_settings(), "enable_google", True)
    monkeypatch.setattr(get_settings(), "connectors_port", 8813)
    connectors_client._cache.clear()

    def described(names):
        return [{"name": n, "description": n, "inputSchema": {"type": "object"}} for n in names]

    async def list_tools(platform):
        return described(every_tool[platform])

    async def call_tool(platform, name, args, token):
        state["calls"] += 1
        return ToolOutcome({"content": [{"type": "text", "text": '{"ok": true}'}]}, None, False, None)

    async def rpc_(url, label, method, params, headers=None, timeout_s=None):
        platform = url.rsplit("/", 2)[-2]
        if method == "tools/list":
            return {"tools": [{**t, "annotations": {"readOnlyHint": True}} for t in described(every_tool[platform])]}
        state["calls"] += 1
        return {"content": [{"type": "text", "text": '{"ok": true}'}]}

    monkeypatch.setattr(tools_client, "list_tools", list_tools)
    monkeypatch.setattr(tools_client, "call_tool", call_tool)
    monkeypatch.setattr(tools_client, "rpc", rpc_)
    return state


@pytest.fixture
def big_plan(monkeypatch):
    """A plan with room for every tool of every platform."""
    roomy = dataclasses.replace(plan_named("free"), calls=100_000, accounts=1_000)

    async def plan_for(db, user_id):
        return roomy, None

    monkeypatch.setattr(quota, "plan_for", plan_for)
    return roomy


async def billed(user_id) -> int:
    await recorder.flush()
    async with sessionmaker()() as db:
        return await usage.calls_this_month(db, user_id)


# ---------------- every tool of every platform ----------------


def test_catalogue_covers_every_platform(every_tool):
    assert set(every_tool) == {"meta", "google", *SPECS}
    assert all(every_tool.values()), [p for p, names in every_tool.items() if not names]


async def test_every_tool_is_logged_and_billed_once(client, services, big_plan, every_tool):
    user = await make_user()
    secret = await link_for(user)
    await connect_meta(user, ["1"])
    await connect_platform(user, "google", ["1"], refresh_token_enc=encrypt("google-refresh"))
    for platform in SPECS:
        await connect_platform(user, platform, ["1"])

    listed = (await client.post(f"/mcp/{secret}", json=rpc("tools/list"))).json()["result"]["tools"]
    names = [t["name"] for t in listed]
    expected = sum(len(v) for v in every_tool.values())
    assert len(names) == len(set(names)) >= expected - 2  # Meta/Google add a built-in tool, one may overlap

    for i, name in enumerate(names):
        ratelimit.store.reset()  # hundreds of calls from one link: past the per-link rate limit otherwise
        r = await client.post(f"/mcp/{secret}", json=rpc("tools/call", {"name": name, "arguments": {}}, i))
        assert "isError" not in r.json()["result"], (name, r.json()["result"])

    rows = await traces(user.id)
    assert [r.tool_name for r in rows] == names  # one row per call, none lost
    assert all(r.status == "success" and r.billable for r in rows)
    assert {r.platform for r in rows} == {"meta", "google", *SPECS}
    assert await billed(user.id) == len(names)


# ---------------- the billing rule ----------------


async def test_refusals_are_logged_but_not_billed(client, services):
    user = await make_user()
    secret = await link_for(user)

    async def call(name, args=None):
        r = await client.post(f"/mcp/{secret}", json=rpc("tools/call", {"name": name, "arguments": args or {}}))
        return r.json()["result"]

    assert (await call("linkedin_ads_list_accounts"))["isError"]  # not connected
    assert (await call("no_such_tool"))["isError"]  # unknown
    await connect_platform(user, "linkedin_ads", ["111", "222"])
    assert (await call("linkedin_ads_list_accounts", {"account_id": "222"}))["isError"]  # not enabled (Free: 1)
    assert "isError" not in await call("linkedin_ads_list_accounts", {"account_id": "111"})

    rows = await traces(user.id)
    assert [(r.tool_name, r.platform, r.status, r.billable) for r in rows] == [
        ("linkedin_ads_list_accounts", "linkedin_ads", "error", False),
        ("no_such_tool", None, "error", False),
        ("linkedin_ads_list_accounts", "linkedin_ads", "blocked", False),
        ("linkedin_ads_list_accounts", "linkedin_ads", "success", True),
    ]
    assert await billed(user.id) == 1


async def test_platform_errors_are_billed_and_refused_logins_are_not(client, services, monkeypatch):
    user = await make_user()
    secret = await link_for(user)
    await connect_meta(user, ["1"])

    def failed(text: str, reconnect: bool) -> ToolOutcome:
        return ToolOutcome({"content": [{"type": "text", "text": text}], "isError": True}, text, reconnect, None)

    outcomes = iter([failed("Bad request", False), failed("Token expired", True)])

    async def call_tool(platform, name, args, token):
        return next(outcomes)

    monkeypatch.setattr(tools_client, "call_tool", call_tool)
    for _ in range(2):
        await client.post(f"/mcp/{secret}", json=rpc("tools/call", {"name": "meta_get_campaigns", "arguments": {}}))
    rows = await traces(user.id)
    assert [(r.status, r.billable) for r in rows] == [("error", True), ("error", False)]


async def test_quota_counts_calls_in_flight(services, monkeypatch):
    """Parallel calls can't all pass the last free slot."""
    import asyncio

    user = await make_user()
    await connect_platform(user, "linkedin_ads", ["1"])
    tight = dataclasses.replace(plan_named("free"), calls=3)

    async def plan_for(db, user_id):
        return tight, None

    monkeypatch.setattr(quota, "plan_for", plan_for)
    gate = asyncio.Event()

    async def slow():
        await gate.wait()
        from app.mcp.calls import Outcome, text_result

        return Outcome(text_result("ok"))

    ctx = McpContext(user.id, "link", None, None, None, None)
    calls = [meter.metered(ctx, meter.ToolCall("linkedin_ads_x", "linkedin_ads", {}), slow) for _ in range(5)]
    tasks = [asyncio.create_task(c) for c in calls]
    await asyncio.sleep(0.2)
    gate.set()
    results = await asyncio.gather(*tasks)
    assert sum(1 for r in results if not r.get("isError")) == 3
    assert await billed(user.id) == 3


# ---------------- the recorder never loses a billable row ----------------


async def test_rows_survive_a_database_outage(monkeypatch, tmp_path):
    spill = tmp_path / "spill.jsonl"
    monkeypatch.setattr(get_settings(), "call_spill_file", str(spill))
    user = await make_user()
    rec = CallRecorder()
    rec.RETRY_DELAYS = (0.01,)
    real_insert = CallRecorder._insert

    async def down(rows):
        raise OSError("database unreachable")

    monkeypatch.setattr(CallRecorder, "_insert", staticmethod(down))
    rec.record({"user_id": user.id, "tool_name": "x", "platform": "meta", "status": "success", "billable": True})
    await rec.flush()
    assert spill.exists() and rec.pending_for(user.id) == 0

    monkeypatch.setattr(CallRecorder, "_insert", staticmethod(real_insert))
    assert await rec.replay_spilled() == 1 and not spill.exists()
    await rec.stop()
    async with sessionmaker()() as db:
        n = await db.scalar(select(func.count()).select_from(ToolCall).where(ToolCall.user_id == user.id))
    assert n == 1
    assert await billed(user.id) == 1


async def test_rows_queued_at_shutdown_are_kept(monkeypatch, tmp_path):
    spill = tmp_path / "spill.jsonl"
    monkeypatch.setattr(get_settings(), "call_spill_file", str(spill))
    rec = CallRecorder()
    rec.start()
    rec._task.cancel()  # writer gone: rows stay queued
    rec.record({"user_id": None, "tool_name": "x", "status": "success", "billable": True})
    await rec.stop(grace=0.01)
    assert len(spill.read_text().splitlines()) == 1
