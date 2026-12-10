"""Google Ads: OAuth connect flow, token refresh, account discovery (including client accounts under manager
accounts) and the built-in `google_ads_get_campaigns` fallback tool."""

from __future__ import annotations

import logging
import re
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import httpx

from app.core.config import get_settings
from app.services.connections import ProviderError
from app.services.meta import map_limit

log = logging.getLogger("venxr.google")

TOKEN_URL = "https://oauth2.googleapis.com/token"
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
SCOPES = ["openid", "email", "https://www.googleapis.com/auth/adwords"]
_TIMEOUT = httpx.Timeout(30.0, connect=5.0)
_SEARCH_TIMEOUT = httpx.Timeout(60.0, connect=5.0)


def redirect_uri() -> str:
    return f"{get_settings().base_url}/oauth/google/callback"


# ---------------- OAuth ----------------


def auth_url(state: str) -> str:
    params = {
        "client_id": get_settings().google_client_id,
        "redirect_uri": redirect_uri(),
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "access_type": "offline",  # get a refresh token
        "prompt": "consent",  # always return a refresh token, even on reconnect
        "include_granted_scopes": "true",
        "state": state,
    }
    return f"https://accounts.google.com/o/oauth2/v2/auth?{urlencode(params)}"


def _json(res: httpx.Response) -> dict[str, Any]:
    try:
        body = res.json() if res.text else {}
    except ValueError:
        return {"raw": res.text[:500]}
    return body if isinstance(body, dict) else {}


async def _token_request(params: dict[str, str]) -> dict[str, Any]:
    s = get_settings()
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            res = await client.post(
                TOKEN_URL, data={"client_id": s.google_client_id, "client_secret": s.google_client_secret, **params}
            )
    except httpx.HTTPError as e:
        raise ProviderError(f"Google OAuth unreachable ({type(e).__name__})") from e
    body = _json(res)
    if res.status_code >= 400:
        detail = body.get("error_description") or body.get("error") or res.reason_phrase
        raise ProviderError(f"Google OAuth error: {detail}", body.get("error") == "invalid_grant")
    return body


@dataclass
class GoogleTokens:
    access_token: str
    refresh_token: str | None
    expires_at: datetime
    scopes: str
    sub: str | None
    email: str | None


async def exchange_code(code: str) -> GoogleTokens:
    t = await _token_request({"code": code, "grant_type": "authorization_code", "redirect_uri": redirect_uri()})
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            info = _json(await client.get(USERINFO_URL, headers={"authorization": f"Bearer {t['access_token']}"}))
    except httpx.HTTPError:
        info = {}
    return GoogleTokens(
        access_token=t["access_token"],
        refresh_token=t.get("refresh_token"),
        expires_at=datetime.now(UTC) + timedelta(seconds=int(t.get("expires_in") or 3600)),
        scopes=str(t.get("scope") or ""),
        sub=info.get("sub"),
        email=info.get("email"),
    )


async def refresh(refresh_token: str) -> tuple[str, datetime]:
    """A fresh access token from a refresh token. Returns (access_token, expires_at)."""
    t = await _token_request({"refresh_token": refresh_token, "grant_type": "refresh_token"})
    return t["access_token"], datetime.now(UTC) + timedelta(seconds=int(t.get("expires_in") or 3600))


# ---------------- Google Ads REST ----------------


def _ads_base() -> str:
    return f"https://googleads.googleapis.com/{get_settings().google_ads_api_version}"


def _headers(token: str, login_customer_id: str | None = None) -> dict[str, str]:
    h = {"authorization": f"Bearer {token}", "content-type": "application/json"}
    # Developer tokens were retired on 9 Sep 2026; sent only if one is still set.
    if dev := get_settings().google_ads_developer_token:
        h["developer-token"] = dev
    if login_customer_id:
        h["login-customer-id"] = login_customer_id
    return h


def _ads_error(status: int, body: dict) -> ProviderError:
    err = body.get("error") or {}
    detail = next((d["errors"][0] for d in err.get("details") or [] if d.get("errors")), None)
    code = next(iter((detail.get("errorCode") or {}).values()), None) if detail else None
    msg = (detail or {}).get("message") or err.get("message") or f"HTTP {status}"
    return ProviderError(f"Google Ads API error{f' ({code})' if code else ''}: {msg}", status == 401)


async def _list_accessible(client: httpx.AsyncClient, token: str) -> list[str]:
    res = await client.get(f"{_ads_base()}/customers:listAccessibleCustomers", headers=_headers(token))
    body = _json(res)
    if res.status_code >= 400:
        raise _ads_error(res.status_code, body)
    return [r.split("/")[1] for r in body.get("resourceNames") or [] if "/" in r]


async def _search(
    client: httpx.AsyncClient,
    token: str,
    customer_id: str,
    gaql: str,
    login_customer_id: str | None,
    max_rows: int = 10_000,
) -> tuple[list[dict], bool]:
    """Runs a GAQL query with pagination. Returns (rows, truncated)."""
    rows: list[dict] = []
    page_token: str | None = None
    while True:
        payload: dict[str, Any] = {"query": gaql, **({"pageToken": page_token} if page_token else {})}
        try:
            res = await client.post(
                f"{_ads_base()}/customers/{customer_id}/googleAds:search",
                headers=_headers(token, login_customer_id),
                json=payload,
                timeout=_SEARCH_TIMEOUT,
            )
        except httpx.HTTPError as e:
            raise ProviderError(f"Google Ads API unreachable ({type(e).__name__})") from e
        body = _json(res)
        if res.status_code >= 400:
            raise _ads_error(res.status_code, body)
        rows.extend(body.get("results") or [])
        page_token = body.get("nextPageToken")
        if not page_token or len(rows) >= max_rows:
            break
    return rows[:max_rows], bool(page_token) or len(rows) > max_rows


@dataclass
class AdsAccount:
    customer_id: str
    name: str | None
    currency: str | None
    login_customer_id: str
    via_manager: str | None


async def _discover(client: httpx.AsyncClient, token: str) -> tuple[list[AdsAccount], list[dict]]:
    """Every non-manager account the user can reach, including those under manager (MCC) accounts."""
    accessible = await _list_accessible(client, token)
    skipped: list[dict] = []
    found: dict[str, AdsAccount] = {}

    async def scan(cid: str) -> None:
        try:
            rows, _ = await _search(
                client,
                token,
                cid,
                "SELECT customer.id, customer.descriptive_name, "
                "customer.currency_code, customer.manager FROM customer LIMIT 1",
                cid,
            )
            c = (rows[0] if rows else {}).get("customer")
            if not c:
                return
            if not c.get("manager"):
                found[cid] = AdsAccount(cid, c.get("descriptiveName"), c.get("currencyCode"), cid, None)
                return
            children, _ = await _search(
                client,
                token,
                cid,
                "SELECT customer_client.id, customer_client.descriptive_name, customer_client.currency_code FROM "
                "customer_client WHERE customer_client.manager = FALSE AND customer_client.status = 'ENABLED'",
                cid,
            )
            for r in children:
                cc = r.get("customerClient") or {}
                child = str(cc.get("id"))
                if child not in found:  # direct access wins; otherwise the first manager that reaches it
                    found[child] = AdsAccount(child, cc.get("descriptiveName"), cc.get("currencyCode"), cid, cid)
        except ProviderError as e:
            if e.reconnect:
                raise
            skipped.append({"customer_id": cid, "error": e.message})

    await map_limit(accessible, 4, scan)
    return list(found.values()), skipped


def format_customer_id(cid: str) -> str:
    return re.sub(r"^(\d{3})(\d{3})(\d{4})$", r"\1-\2-\3", cid)


async def list_accounts(access_token: str) -> list[dict]:
    """Accounts the user can reach: [{id, name, currency, status, business}]."""
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        accounts, _ = await _discover(client, access_token)
    return [
        {
            "id": format_customer_id(a.customer_id),
            "name": a.name or f"Account {format_customer_id(a.customer_id)}",
            "currency": a.currency or "",
            "status": "ENABLED",
            "business": f"Manager {format_customer_id(a.via_manager)}" if a.via_manager else None,
        }
        for a in accounts
    ]


async def get_campaigns(
    access_token: str,
    *,
    customer_id: str | None,
    login_customer_id: str | None,
    include_removed: bool,
    max_accounts: int,
    max_campaigns_per_account: int,
) -> dict[str, Any]:
    """Campaigns per account, for every reachable account or just one."""

    def clean(v: str | None) -> str | None:
        return re.sub(r"\D", "", v or "") or None

    cid, login = clean(customer_id), clean(login_customer_id)
    skipped: list[dict] = []
    truncated = False
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        if cid and login:
            targets = [AdsAccount(cid, None, None, login, login)]
        else:
            accounts, skipped = await _discover(client, access_token)
            if cid:
                targets = [next((a for a in accounts if a.customer_id == cid), AdsAccount(cid, None, None, cid, None))]
            else:
                truncated = len(accounts) > max_accounts
                targets = accounts[:max_accounts]
        where = "" if include_removed else "WHERE campaign.status != 'REMOVED'"
        gaql = (
            "SELECT campaign.id, campaign.name, campaign.status, campaign.serving_status, "
            "campaign.advertising_channel_type, campaign.bidding_strategy_type, campaign_budget.amount_micros "
            f"FROM campaign {where} ORDER BY campaign.name"
        )

        async def one(acc: AdsAccount) -> dict:
            try:
                rows, more = await _search(
                    client, access_token, acc.customer_id, gaql, acc.login_customer_id, max_campaigns_per_account
                )
            except ProviderError as e:
                if e.reconnect:
                    raise
                return {**asdict(acc), "error": e.message, "campaigns": []}
            campaigns = [_campaign(r) for r in rows]
            return {
                **asdict(acc),
                "campaign_count": len(campaigns),
                "campaigns_truncated": more,
                "campaigns": campaigns,
            }

        results = await map_limit(targets, 4, one)
    out: dict[str, Any] = {
        "platform": "google_ads",
        "note": "budget_amount is in the account currency (converted from micros).",
        "account_count": len(results),
        "accounts_truncated": truncated,
        "total_campaigns": sum(len(a["campaigns"]) for a in results),
        "accounts": results,
    }
    if skipped:
        out["skipped_accounts"] = skipped
    return out


def _campaign(r: dict) -> dict:
    c, b = r.get("campaign") or {}, r.get("campaignBudget") or {}
    micros = b.get("amountMicros")
    return {
        "id": c.get("id"),
        "name": c.get("name"),
        "status": c.get("status"),
        "serving_status": c.get("servingStatus"),
        "channel_type": c.get("advertisingChannelType"),
        "bidding_strategy_type": c.get("biddingStrategyType"),
        "budget_amount": int(micros) / 1e6 if micros is not None else None,
    }
