"""Call log: filters, pagination, plan retention, user scoping, call detail."""

from __future__ import annotations

import json
import uuid

from tests.conftest import make_user
from tests.test_dashboard import add_call, sql


async def test_filters_and_stats(user_client):
    c, user = user_client
    other = await make_user()
    await add_call(user.id, tool="get_campaigns")
    await add_call(user.id, tool="get_insights", status="error", error="Rate limit hit")
    await add_call(user.id, tool="gads_query", platform="google")
    await add_call(user.id, tool="create_ad", status="blocked")
    await add_call(other.id, tool="get_campaigns")

    d = (await c.get("/api/v1/activity")).json()
    assert d["total"] == 4 and d["page"] == 1 and d["pages"] == 1 and d["retentionDays"] == 7
    assert d["tools"] == ["create_ad", "gads_query", "get_campaigns", "get_insights"]
    assert d["stats"]["total"] == 4 and d["stats"]["errors"] == 1 and d["stats"]["blocked"] == 1
    assert {p["platform"]: p["calls"] for p in d["stats"]["byPlatform"]} == {"meta": 3, "google": 1}
    assert d["rows"][0]["userEmail"] is None

    async def tools(**params):
        r = await c.get("/api/v1/activity", params=params)
        assert r.status_code == 200, r.text
        return sorted(x["toolName"] for x in r.json()["rows"])

    assert await tools(platform="google") == ["gads_query"]
    assert await tools(status="error") == ["get_insights"]
    assert await tools(tool="create_ad") == ["create_ad"]
    assert await tools(q="rate limit") == ["get_insights"]
    assert await tools(q="campaign") == ["get_campaigns"]
    assert await tools(q="100%") == []  # wildcards are literal
    assert len(await tools(platform="tiktok", status="weird")) == 4  # unknown filters are ignored


async def test_pagination(user_client):
    c, user = user_client
    await sql(
        """insert into tool_calls(user_id, tool_name, platform, status, created_at)
           select :u, 'bulk_tool', 'meta', 'success', now() - make_interval(secs => g) from generate_series(1, 60) g""",
        u=user.id,
    )
    p1 = (await c.get("/api/v1/activity")).json()
    p2 = (await c.get("/api/v1/activity", params={"page": 2})).json()
    assert (p1["total"], p1["pages"], len(p1["rows"]), len(p2["rows"])) == (60, 2, 50, 10)
    assert not {r["id"] for r in p1["rows"]} & {r["id"] for r in p2["rows"]}
    assert (await c.get("/api/v1/activity", params={"page": 0})).status_code == 422


async def test_retention_follows_plan(user_client):
    c, user = user_client
    await add_call(user.id, tool="recent_tool", days_ago=1)
    await add_call(user.id, tool="old_tool", days_ago=10)
    assert [r["toolName"] for r in (await c.get("/api/v1/activity")).json()["rows"]] == ["recent_tool"]
    await sql(
        """insert into subscriptions(user_id, provider, provider_subscription_id, plan, status)
           values (:u, 'dodo', :s, 'starter', 'active')""",
        u=user.id,
        s=f"sub_{uuid.uuid4().hex}",
    )
    d = (await c.get("/api/v1/activity")).json()
    assert d["retentionDays"] == 30 and [r["toolName"] for r in d["rows"]] == ["recent_tool", "old_tool"]


async def test_call_detail_is_scoped(user_client):
    c, user = user_client
    other = await make_user()
    mine = await sql(
        """insert into tool_calls(user_id, tool_name, platform, status, arguments, response_body, upstream_calls,
                                  request_id)
           values (:u, 'get_campaigns', 'meta', 'success', cast(:a as jsonb), cast(:b as jsonb),
                   cast(:c as jsonb), 'r1')
           returning id""",
        u=user.id,
        a=json.dumps({"ad_account_id": "act_1"}),
        b=json.dumps({"data": []}),
        c=json.dumps([{"method": "GET", "path": "/act_1/campaigns"}]),
    )
    theirs = await sql(
        "insert into tool_calls(user_id, tool_name, status) values (:u, 'x', 'success') returning id", u=other.id
    )
    r = await c.get(f"/api/v1/activity/{mine[0]['id']}")
    assert r.status_code == 200
    d = r.json()
    assert d["arguments"] == {"ad_account_id": "act_1"} and d["upstreamCount"] == 1 and d["requestId"] == "r1"
    assert (await c.get(f"/api/v1/activity/{theirs[0]['id']}")).status_code == 404
    assert (await c.get("/api/v1/activity/abc")).status_code == 404
    assert (await c.get("/api/v1/activity/99999999999999999999")).status_code == 404
