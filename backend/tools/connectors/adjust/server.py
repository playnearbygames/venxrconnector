"""Adjust connector (MCP server). Read-only.

Tools:
- list_accounts: the apps this Adjust login can read (Report Service API: filters_data?required_filters=apps)
- run_report: installs, clicks, impressions, sessions, events, cost and revenue per app or per network + campaign
  over a date range, optionally per day (Report Service API: GET /reports-service/report)

The person's Adjust API token (X-Platform-Token) is sent as a bearer token. Apps the person didn't switch on are
refused (X-Allowed-Accounts). One report covers all asked apps in one call. Adjust converts money to one
currency per report (ADJUST_CURRENCY, default USD) and reports days at ADJUST_UTC_OFFSET (default +00:00).
"""
from __future__ import annotations

import os
import re
from datetime import date
from typing import Any

from kit import Connector, Context, ToolError, current

BASE = os.getenv("ADJUST_BASE", "https://automate.adjust.com").rstrip("/")
CURRENCY = os.getenv("ADJUST_CURRENCY", "USD").upper()
UTC_OFFSET = os.getenv("ADJUST_UTC_OFFSET", "+00:00")
_TOKEN = re.compile(r"^[A-Za-z0-9]{4,40}$")
_CUR = re.compile(r"^[A-Z]{3}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
LEVELS = {"account": ["app_token", "app", "currency_code"],
          "campaign": ["app_token", "app", "currency_code", "network", "campaign", "campaign_id_network"]}
METRICS = ["installs", "clicks", "impressions", "cost", "revenue", "all_revenue", "sessions", "events"]
_INT = {"installs", "clicks", "impressions", "sessions", "events"}
_EMPTY = {"", "unknown", "n/a", "none"}

c = Connector("adjust", "Adjust", account_key="account_id",
              instructions="Read-only access to Adjust: apps and Report Service reports (installs, clicks, "
                           "impressions, sessions, events, cost, revenue) by network and campaign.")


def _auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {current().token}", "Accept": "application/json"}


@c.tool()
async def list_accounts(ctx: Context) -> dict[str, Any]:
    """The apps this Adjust login can read: app token (id) and name. Reports come in one currency
    (the currency field)."""
    body = await c.json("GET", f"{BASE}/reports-service/filters_data", headers=_auth(),
                        params={"required_filters": "apps"})
    apps = (body.get("apps") or []) if isinstance(body, dict) else []
    out = {str(a.get("id")): {"id": str(a.get("id")), "name": a.get("name") or str(a.get("id")),
                              "currency": CURRENCY, "timezone": f"UTC{UTC_OFFSET}", "status": None}
           for a in apps if isinstance(a, dict) and a.get("id")}
    rows = c.only_allowed(sorted(out.values(), key=lambda a: str(a["name"]).lower()))
    return {"accounts": rows, "count": len(rows)}


def _num(name: str, v: Any) -> float | int:
    try:
        f = float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return 0
    return int(f) if name in _INT else round(f, 2)


def _row(raw: dict[str, Any], level: str, by_day: bool, names: dict[str, str], cur: str) -> dict[str, Any]:
    tok = str(raw.get("app_token") or "")
    row: dict[str, Any] = {"account_id": tok, "account_name": raw.get("app") or names.get(tok),
                           "currency": raw.get("currency_code") or cur}
    if by_day:
        row["date"] = str(raw.get("day") or "")[:10]
    if level == "campaign":
        net, camp = str(raw.get("network") or ""), str(raw.get("campaign") or "")
        cid = str(raw.get("campaign_id_network") or "")
        row.update(campaign_id=cid if cid.lower() not in _EMPTY else f"{net}::{camp}", campaign_name=camp,
                   network=net)
    m = {k: _num(k, raw.get(k)) for k in METRICS}
    row.update(spend=float(m["cost"]), impressions=m["impressions"], clicks=m["clicks"], installs=m["installs"],
               conversions=float(m["installs"]), conversion_value=float(m["revenue"]),
               all_revenue=float(m["all_revenue"]), sessions=m["sessions"], events=m["events"])
    return row


@c.tool(deadline_arg="deadline")
async def run_report(ctx: Context, accounts: list[dict[str, Any]], start_date: str, end_date: str,
                     level: str = "campaign", by_day: bool = False, wait_s: float = 40,
                     deadline: float | None = None) -> dict[str, Any]:
    """Installs, clicks, impressions, sessions, events, cost (spend) and in-app revenue (conversion_value; all_revenue
    adds ad revenue) for these apps (accounts as list_accounts gave them), at account (app) or campaign
    (network + campaign) level, optionally per day. conversions = installs."""
    if not isinstance(accounts, list) or not accounts or not all(isinstance(a, dict) for a in accounts):
        raise ToolError("Which apps? Pass accounts as list_accounts returned them.")
    accts = list({aid: {**a, "id": aid} for a in accounts for aid in [c.allow(a.get("id"))]}.values())
    if len(accts) > 50 or any(not _TOKEN.match(a["id"]) for a in accts):
        raise ToolError("accounts must be up to 50 Adjust apps (alphanumeric app tokens).")
    if level not in LEVELS:
        raise ToolError("level must be account or campaign (Adjust reports apps, networks and campaigns).")
    for d in (start_date, end_date):
        if not _DATE.match(str(d)):
            raise ToolError(f"'{d}' isn't a YYYY-MM-DD date.")
    if date.fromisoformat(start_date) > date.fromisoformat(end_date):
        raise ToolError("start_date is after end_date.")
    curs = {str(a.get("currency") or "").upper() for a in accts}
    cur = curs.pop() if len(curs) == 1 else CURRENCY
    cur = cur if _CUR.match(cur) else CURRENCY
    dims = LEVELS[level] + (["day"] if by_day else [])
    params = {"app_token__in": ",".join(a["id"] for a in accts), "date_period": f"{start_date}:{end_date}",
              "dimensions": ",".join(dims), "metrics": ",".join(METRICS), "currency": cur,
              "utc_offset": UTC_OFFSET, "format_dates": "false"}
    body = await c.json("GET", f"{BASE}/reports-service/report", headers=_auth(), params=params)
    raw = (body.get("rows") or []) if isinstance(body, dict) else []
    want = {a["id"] for a in accts}
    if {str(r.get("app_token")) for r in raw} - want:
        raise ToolError("The report included apps that weren't asked for.")
    names = {a["id"]: str(a.get("name") or "") for a in accts}
    rows = sorted((_row(r, level, by_day, names, cur) for r in raw),
                  key=lambda x: (x["account_id"], x.get("date", ""), x.get("network", ""), x.get("campaign_name", "")))
    for w in ((body.get("warnings") or []) if isinstance(body, dict) else [])[:5]:
        current().notes.append(f"Adjust: {w}")
    got = sorted({str(r["currency"]) for r in rows if r.get("currency")})
    return c.rows_out(rows, status="done", level=level, currency=got[0] if len(got) == 1 else cur)


def main() -> None:
    c.run(8000)


if __name__ == "__main__":
    main()
