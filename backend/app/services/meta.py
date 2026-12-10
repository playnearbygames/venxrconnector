"""Meta (Facebook/Instagram) Marketing API: OAuth connect flow, ad-account discovery and the built-in
`meta_get_campaigns` fallback tool."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
from collections.abc import Awaitable, Callable, Iterable
from datetime import UTC, datetime, timedelta
from typing import Any, TypeVar
from urllib.parse import urlencode

import httpx

from app.core.config import get_settings
from app.services.connections import ProviderError

log = logging.getLogger("venxr.meta")

GRAPH = "https://graph.facebook.com"
_TIMEOUT = httpx.Timeout(30.0, connect=5.0)
T = TypeVar("T")
R = TypeVar("R")

ACCOUNT_FIELDS = "id,account_id,name,currency,account_status,timezone_name"
CAMPAIGN_FIELDS = ",".join(
    [
        "id",
        "name",
        "status",
        "effective_status",
        "objective",
        "buying_type",
        "bid_strategy",
        "daily_budget",
        "lifetime_budget",
        "budget_remaining",
        "start_time",
        "stop_time",
        "created_time",
        "updated_time",
    ]
)
ACCOUNT_STATUS = {
    1: "ACTIVE",
    2: "DISABLED",
    3: "UNSETTLED",
    7: "PENDING_RISK_REVIEW",
    8: "PENDING_SETTLEMENT",
    9: "IN_GRACE_PERIOD",
    100: "PENDING_CLOSURE",
    101: "CLOSED",
    201: "ANY_ACTIVE",
    202: "ANY_CLOSED",
}


def _v() -> str:
    return get_settings().meta_api_version


def redirect_uri() -> str:
    return f"{get_settings().base_url}/oauth/meta/callback"


async def map_limit(items: Iterable[T], limit: int, fn: Callable[[T], Awaitable[R]]) -> list[R]:
    """Runs `fn` over items with at most `limit` in flight, preserving order."""
    sem = asyncio.Semaphore(limit)

    async def run(item: T) -> R:
        async with sem:
            return await fn(item)

    return list(await asyncio.gather(*(run(i) for i in items)))


# ---------------- OAuth ----------------


def auth_url(state: str) -> str:
    s = get_settings()
    params = {"client_id": s.meta_app_id, "redirect_uri": redirect_uri(), "state": state}
    # Business-type apps (Facebook Login for Business) define permissions in a "configuration";
    # classic Facebook Login apps take a scope list.
    if s.meta_config_id:
        params["config_id"] = s.meta_config_id
    else:
        params["scope"] = s.meta_scopes
    params["response_type"] = "code"
    params["auth_type"] = "rerequest"  # re-asks for any permission declined last time
    return f"https://{s.meta_login_host}/{_v()}/dialog/oauth?{urlencode(params)}"


async def _graph_fetch(client: httpx.AsyncClient, url: str, params: dict[str, str]) -> dict[str, Any]:
    try:
        res = await client.get(url, params=params)
    except httpx.HTTPError as e:
        raise ProviderError(f"Meta API unreachable ({type(e).__name__})") from e
    try:
        body = res.json() if res.text else {}
    except ValueError:
        body = {"raw": res.text[:500]}
    if res.status_code >= 400 or (isinstance(body, dict) and body.get("error")):
        e = (body.get("error") if isinstance(body, dict) else None) or {}
        code = e.get("code") if isinstance(e, dict) else None
        message = (e.get("message") if isinstance(e, dict) else None) or res.reason_phrase
        # 190 = invalid/expired/revoked token, 102 = session invalid. Permission errors on a single ad account
        # (10, 200-299) don't mean the whole connection is dead, so they aren't flagged.
        raise ProviderError(f"Meta API error{f' {code}' if code else ''}: {message}", code in (190, 102))
    return body if isinstance(body, dict) else {}


def _proof(token: str) -> str:
    return hmac.new(get_settings().meta_app_secret.encode(), token.encode(), hashlib.sha256).hexdigest()


async def _graph_get(client: httpx.AsyncClient, token: str, path: str, params: dict[str, str] | None = None) -> dict:
    # appsecret_proof is required when "Require App Secret" is on, and recommended always.
    query = {**(params or {}), "access_token": token, "appsecret_proof": _proof(token)}
    return await _graph_fetch(client, f"{GRAPH}/{_v()}{path}", query)


async def exchange_code(code: str) -> tuple[str, datetime | None, list[str]]:
    """Exchanges the OAuth code, upgrades to a long-lived (~60 day) token, and asks Meta (debug_token) which
    permissions were granted and when the token expires. Returns (access_token, expires_at, scopes)."""
    s = get_settings()
    base = f"{GRAPH}/{_v()}/oauth/access_token"
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        short = await _graph_fetch(
            client,
            base,
            {
                "client_id": s.meta_app_id,
                "client_secret": s.meta_app_secret,
                "redirect_uri": redirect_uri(),
                "code": code,
            },
        )
        if not short.get("access_token"):
            raise ProviderError("Meta didn't return an access token.")
        # System-user tokens are already long-lived and Meta may refuse the swap; then keep the original.
        long: dict[str, Any] = {}
        try:
            long = await _graph_fetch(
                client,
                base,
                {
                    "grant_type": "fb_exchange_token",
                    "client_id": s.meta_app_id,
                    "client_secret": s.meta_app_secret,
                    "fb_exchange_token": short["access_token"],
                },
            )
        except ProviderError as e:
            log.warning("long-lived token swap skipped: %s", e.message[:200])
        token = long.get("access_token") or short["access_token"]
        dbg = await _graph_fetch(
            client,
            f"{GRAPH}/{_v()}/debug_token",
            {"input_token": token, "access_token": f"{s.meta_app_id}|{s.meta_app_secret}"},
        )
    data = dbg.get("data") or {}
    scopes: list[str] = list(data.get("scopes") or [])
    if "ads_read" not in scopes and "ads_management" not in scopes:
        raise ProviderError("Meta didn't grant ads_read. Connect again and allow access to your ad accounts.")
    exp = int(data.get("expires_at") or 0)
    expires_in = int(long.get("expires_in") or 0)
    if exp > 0:
        expires_at: datetime | None = datetime.fromtimestamp(exp, UTC)
    elif expires_in > 0:
        expires_at = datetime.now(UTC) + timedelta(seconds=expires_in)
    else:
        expires_at = None
    return token, expires_at, scopes


async def get_me(access_token: str) -> dict[str, str]:
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        me = await _graph_get(client, access_token, "/me", {"fields": "id,name"})
    return {"id": str(me.get("id") or ""), "name": str(me.get("name") or "")}


# ---------------- Ad accounts ----------------


async def _graph_list(
    client: httpx.AsyncClient, token: str, path: str, params: dict[str, str], max_items: int
) -> tuple[list[dict], bool]:
    """Follows cursor pagination until `max_items` or no more pages. Returns (items, has_more)."""
    items: list[dict] = []
    after: str | None = None
    while True:
        page = await _graph_get(
            client,
            token,
            path,
            {**params, "limit": str(min(100, max_items - len(items))), **({"after": after} if after else {})},
        )
        items.extend(page.get("data") or [])
        paging = page.get("paging") or {}
        after = (paging.get("cursors") or {}).get("after") if paging.get("next") else None
        if not after or len(items) >= max_items:
            break
    return items[:max_items], bool(after)


async def _discover(client: httpx.AsyncClient, token: str, max_items: int) -> tuple[list[dict], bool]:
    """Every ad account the user can reach: assigned to the person (/me/adaccounts) plus owned by or shared with
    each Business Manager they belong to. The business part is best-effort (needs business_management)."""
    found: dict[str, dict] = {}
    direct, has_more = await _graph_list(client, token, "/me/adaccounts", {"fields": ACCOUNT_FIELDS}, max_items)
    for a in direct:
        found[a["id"]] = a
    try:
        businesses, _ = await _graph_list(client, token, "/me/businesses", {"fields": "id,name"}, 50)
    except ProviderError as e:
        if e.reconnect:
            raise
        businesses = []

    more = [has_more]

    async def scan(biz: dict) -> None:
        for edge in ("owned_ad_accounts", "client_ad_accounts"):
            if len(found) >= max_items:
                return
            try:
                items, edge_more = await _graph_list(
                    client, token, f"/{biz['id']}/{edge}", {"fields": ACCOUNT_FIELDS}, max_items - len(found)
                )
            except ProviderError:
                continue  # no access to this edge for this business
            more[0] = more[0] or edge_more
            for a in items:
                if a["id"] in found:
                    found[a["id"]].setdefault("business_name", biz.get("name"))
                elif len(found) < max_items:
                    found[a["id"]] = {**a, "business_name": biz.get("name")}

    await map_limit(businesses, 3, scan)
    return list(found.values()), more[0]


def _status(a: dict) -> str:
    raw = a.get("account_status")
    return ACCOUNT_STATUS.get(raw, str(raw)) if isinstance(raw, int) else str(raw)


async def list_ad_accounts(access_token: str, max_items: int = 500) -> list[dict]:
    """The ad accounts this token can see: [{id, name, currency, status, business}]."""
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        accounts, _ = await _discover(client, access_token, max_items)
    return [
        {
            "id": a["id"],
            "name": a.get("name"),
            "currency": a.get("currency"),
            "status": _status(a),
            "business": a.get("business_name"),
        }
        for a in accounts
    ]


# ---------------- Campaigns (built-in fallback tool) ----------------


async def get_campaigns(
    access_token: str,
    *,
    ad_account_id: str | None,
    effective_status: list[str] | None,
    max_accounts: int,
    max_campaigns_per_account: int,
) -> dict[str, Any]:
    """Campaigns per ad account, for every reachable account or just one."""
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        more_accounts = False
        if ad_account_id:
            aid = (
                ad_account_id
                if ad_account_id.startswith("act_")
                else f"act_{''.join(filter(str.isdigit, ad_account_id))}"
            )
            accounts = [await _graph_get(client, access_token, f"/{aid}", {"fields": ACCOUNT_FIELDS})]
        else:
            accounts, more_accounts = await _discover(client, access_token, max_accounts)
        params = {"fields": CAMPAIGN_FIELDS}
        if effective_status:
            params["effective_status"] = json.dumps(effective_status)

        async def one(acc: dict) -> dict:
            base = {
                "ad_account_id": acc.get("id"),
                "name": acc.get("name"),
                "currency": acc.get("currency"),
                "timezone": acc.get("timezone_name"),
                "account_status": _status(acc),
            }
            if acc.get("business_name"):
                base["business"] = acc["business_name"]
            try:
                items, has_more = await _graph_list(
                    client, access_token, f"/{acc['id']}/campaigns", params, max_campaigns_per_account
                )
            except ProviderError as e:
                if e.reconnect and len(accounts) == 1:
                    raise
                return {**base, "error": e.message, "campaigns": []}
            return {**base, "campaign_count": len(items), "campaigns_truncated": has_more, "campaigns": items}

        results = await map_limit(accounts, 3, one)
    return {
        "platform": "meta",
        "note": "Budgets (daily_budget, lifetime_budget, budget_remaining) are in the account currency minor unit, "
        "e.g. cents for USD.",
        "account_count": len(results),
        "accounts_truncated": more_accounts,
        "total_campaigns": sum(len(a["campaigns"]) for a in results),
        "accounts": results,
    }
