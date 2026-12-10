"""AppsFlyer connector (MCP server). Read-only.

Tools:
- list_accounts: the apps this API token can read (App list API: GET /api/mng/apps)
- run_report: installs, clicks, impressions, cost and revenue per app or per media source + campaign over a date
  range, optionally per day (Pull API aggregate v5: partners_report, partners_by_date_report)

The person's AppsFlyer API token V2 (X-Platform-Token) is sent as a bearer token. Apps the person didn't switch on
are refused (X-Allowed-Accounts). AppsFlyer limits aggregate reports strictly per app and per day, so the
connector makes one call per app per report and keeps answers for a few minutes (APPSFLYER_CACHE_S).
"""
from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import os
import re
import time
from datetime import date
from typing import Any
from urllib.parse import urljoin, urlparse

from kit import ApiError, Connector, Context, ToolError, current

BASE = os.getenv("APPSFLYER_BASE", "https://hq1.appsflyer.com").rstrip("/")
REPORT_HOSTS = tuple(h.strip().lower() for h in os.getenv("APPSFLYER_REPORT_HOSTS", "appsflyer.com").split(",")
                     if h.strip())
PAGE = max(1, min(int(os.getenv("APPSFLYER_PAGE_SIZE", "1000")), 1000))
CACHE_S = float(os.getenv("APPSFLYER_CACHE_S", "600"))
_APP = re.compile(r"^[A-Za-z0-9._-]{2,200}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
LEVELS = ("account", "campaign")

c = Connector("appsflyer", "AppsFlyer", account_key="account_id",
              instructions="Read-only access to AppsFlyer: apps and aggregate user-acquisition reports "
                           "(installs, clicks, impressions, cost, revenue) by media source and campaign.")

# CSV header (lower case, as AppsFlyer writes it) -> shared column name. Other columns are left out.
COLUMNS = {
    "date": "date", "media source (pid)": "media_source", "campaign (c)": "campaign_name",
    "impressions": "impressions", "clicks": "clicks", "installs": "installs", "sessions": "sessions",
    "loyal users": "loyal_users", "total revenue": "conversion_value", "total cost": "spend",
}
_SUM = ("impressions", "clicks", "installs", "sessions", "loyal_users", "spend", "conversion_value")
_INT = {"impressions", "clicks", "installs", "sessions", "loyal_users"}
_CACHE: dict[tuple[str, ...], tuple[float, list[dict[str, Any]]]] = {}


def _auth(accept: str = "application/json") -> dict[str, str]:
    return {"Authorization": f"Bearer {current().token}", "Accept": accept}


@c.tool()
async def list_accounts(ctx: Context) -> dict[str, Any]:
    """The apps this AppsFlyer token can read: app id, name, platform, currency and time zone."""
    out: list[dict[str, Any]] = []
    offset = 0
    for _ in range(100):
        body = await c.json("GET", f"{BASE}/api/mng/apps", headers=_auth(), params={"limit": PAGE, "offset": offset})
        if not isinstance(body, dict):
            break
        data = body.get("data") or []
        for a in data:
            at = a.get("attributes") or {}
            out.append({"id": str(a.get("id")), "name": at.get("name") or str(a.get("id")),
                        "currency": at.get("currency"), "timezone": at.get("time_zone"), "status": None,
                        "platform": at.get("platform")})
        total = int((body.get("meta") or {}).get("total_items") or 0)
        offset += len(data)
        if not data or offset >= total:
            break
    out = c.only_allowed(sorted({a["id"]: a for a in out if a["id"]}.values(), key=lambda a: str(a["name"]).lower()))
    return {"accounts": out, "count": len(out)}


def _num(name: str, v: str) -> float | int:
    v = (v or "").strip().replace(",", "")
    try:
        f = float(v)
    except ValueError:
        return 0                                # AppsFlyer writes N/A where a metric doesn't apply
    return int(f) if name in _INT else f


def parse_csv(text: str) -> list[dict[str, Any]]:
    """Aggregate report CSV: one header row, then one row per (date,) agency, media source and campaign."""
    rows: list[dict[str, Any]] = []
    header: list[str | None] | None = None
    for rec in csv.reader(io.StringIO(text)):
        if not rec or not any(x.strip() for x in rec):
            continue
        if header is None:
            header = [COLUMNS.get(h.strip().lower()) for h in rec]
            continue
        row: dict[str, Any] = {}
        for name, v in zip(header, rec):
            if name in ("date", "media_source", "campaign_name"):
                row[name] = v.strip()
            elif name:
                row[name] = _num(name, v)
        rows.append(row)
    return rows


def _host_ok(host: str | None) -> bool:
    h = (host or "").lower()
    return any(h == x or h.endswith("." + x) for x in REPORT_HOSTS)


async def _fetch(app: str, report: str, params: dict[str, str]) -> list[dict[str, Any]]:
    """One aggregate report for one app. AppsFlyer answers with a redirect to the CSV, which is followed only to
    allowed hosts (APPSFLYER_REPORT_HOSTS); the token is sent only to the API host."""
    key = (hashlib.sha256(current().token.encode()).hexdigest()[:24], app, report,
           *(f"{k}={v}" for k, v in sorted(params.items())))
    hit = _CACHE.get(key)
    if hit and hit[0] > time.monotonic():
        return hit[1]
    url = f"{BASE}/api/agg-data/export/app/{app}/{report}/v5"
    try:
        r = await c.request("GET", url, headers=_auth("text/csv"), params=params)
        for _ in range(3):
            if r.status_code not in (301, 302, 303, 307, 308):
                break
            loc = urljoin(str(r.url), r.headers.get("location", ""))
            u = urlparse(loc)
            if u.scheme not in ("https", "http") or not _host_ok(u.hostname) or (
                    u.scheme == "http" and u.hostname not in ("127.0.0.1", "localhost")):
                raise ToolError("AppsFlyer sent a report link venxr doesn't download from.")
            same = u.hostname == urlparse(BASE).hostname
            r = await c.request("GET", loc, headers=_auth("text/csv") if same else {"Accept": "text/csv"})
    except ApiError as e:
        if e.status == 400 and "limit" in str(e).lower():
            raise ToolError(f"AppsFlyer's report quota for app {app} is used up for now ({e}). It resets at "
                            "00:00 UTC; ranges of 3+ days allow 24 calls per app per day, 1-2 day ranges one "
                            "call per minute.") from None
        if e.status == 404:
            raise ToolError(f"AppsFlyer: app {app} wasn't found or this token can't read it (HTTP 404).") from None
        raise
    if 300 <= r.status_code < 400:
        raise ApiError("too many redirects for the report", r.status_code)
    rows = parse_csv(r.content.decode("utf-8-sig", errors="replace"))
    if CACHE_S > 0:
        now = time.monotonic()
        for k in [k for k, v in _CACHE.items() if v[0] <= now]:
            _CACHE.pop(k, None)
        _CACHE[key] = (now + CACHE_S, rows)
    return rows


def _shape(acct: dict[str, Any], raw: list[dict[str, Any]], level: str, by_day: bool) -> list[dict[str, Any]]:
    """Add up AppsFlyer's rows (split by agency too) to the asked level."""
    groups: dict[tuple[str, ...], dict[str, Any]] = {}
    for r in raw:
        k = ((r.get("date", ""),) if by_day else ()) + (
            (r.get("media_source", ""), r.get("campaign_name", "")) if level == "campaign" else ())
        g = groups.get(k)
        if g is None:
            g = {"account_id": acct["id"], "account_name": acct.get("name"), "currency": acct.get("currency")}
            if by_day:
                g["date"] = r.get("date", "")
            if level == "campaign":
                ms, cn = r.get("media_source", ""), r.get("campaign_name", "")
                g.update(campaign_id=f"{ms}::{cn}", campaign_name=cn, media_source=ms)
            g.update({m: 0 for m in _SUM})
            groups[k] = g
        for m in _SUM:
            g[m] += r.get(m, 0)
    out = []
    for g in groups.values():
        g["spend"] = round(float(g["spend"]), 2)
        g["conversion_value"] = round(float(g["conversion_value"]), 2)
        g["conversions"] = float(g["installs"])
        out.append(g)
    return sorted(out, key=lambda x: (x.get("date", ""), x.get("media_source", ""), x.get("campaign_name", "")))


@c.tool(deadline_arg="deadline")
async def run_report(ctx: Context, accounts: list[dict[str, Any]], start_date: str, end_date: str,
                     level: str = "campaign", by_day: bool = False, wait_s: float = 40,
                     deadline: float | None = None) -> dict[str, Any]:
    """Installs, clicks, impressions, sessions, loyal users, cost (spend) and revenue (conversion_value) for these
    apps (accounts as list_accounts gave them), at account (app) or campaign (media source + campaign) level,
    optionally per day. Money is in each app's currency. User acquisition only (not retargeting), by install
    date (LTV cohorts). conversions = installs."""
    if not isinstance(accounts, list) or not accounts or not all(isinstance(a, dict) for a in accounts):
        raise ToolError("Which apps? Pass accounts as list_accounts returned them.")
    accts = list({aid: {**a, "id": aid} for a in accounts for aid in [c.allow(a.get("id"))]}.values())
    if len(accts) > 50 or any(not _APP.match(a["id"]) for a in accts):
        raise ToolError("accounts must be up to 50 AppsFlyer apps (ids like com.example.app or id123456789).")
    if level not in LEVELS:
        raise ToolError("level must be account or campaign (AppsFlyer reports apps, media sources and campaigns).")
    for d in (start_date, end_date):
        if not _DATE.match(str(d)):
            raise ToolError(f"'{d}' isn't a YYYY-MM-DD date.")
    if date.fromisoformat(start_date) > date.fromisoformat(end_date):
        raise ToolError("start_date is after end_date.")
    report = "partners_by_date_report" if by_day else "partners_report"
    sem = asyncio.Semaphore(4)

    async def one(a: dict[str, Any]) -> list[dict[str, Any]]:
        params = {"from": start_date, "to": end_date, "currency": "preferred"}
        tz = str(a.get("timezone") or "")
        if tz and tz.upper() not in ("UTC", "GMT", "ETC/UTC"):
            params["timezone"] = tz             # must match the app's setting; it's what the app list reports
        async with sem:
            return _shape(a, await _fetch(a["id"], report, params), level, by_day)

    rows = [r for part in await asyncio.gather(*(one(a) for a in accts)) for r in part]
    cur = sorted({str(a.get("currency")) for a in accts if a.get("currency")})
    return c.rows_out(rows, status="done", level=level, currency=cur[0] if len(cur) == 1 else None)


def main() -> None:
    c.run(8000)


if __name__ == "__main__":
    main()
