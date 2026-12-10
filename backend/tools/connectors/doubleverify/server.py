"""DoubleVerify connector (MCP server). Read-only verification reporting: no spend, no changes.

Tools:
- list_accounts: the advertisers this token can report on (values of the request type's Advertiser dimension)
- run_report: start a Report Data API request for these advertisers and dates and wait for it up to `wait_s`;
  returns the rows, or {status: "running", report_ref} to collect later
- get_report: wait for a report started earlier (report_ref) and return its rows when it's done

The person's Data API token (made in DV Pinnacle under Analytics > Data API) arrives as X-Platform-Token and is
sent as "Authorization: Bearer <token>". Report Data API: POST /requests, GET /requests/{id}/status, then
GET /requests/{id}/data (CSV). Dimension and metric ids differ per request type, so the connector looks them up
by name (GET /requestTypes/{id}/dimensions and /metrics).
DoubleVerify identifies advertisers, campaigns and placements by name, so an account id is the advertiser name
with "," and "%" escaped (the allow-list is comma separated). Rows use venxr's shared column names: account_id,
account_name, date, campaign_*, adset_* (placement), impressions = monitored ads; DoubleVerify's metrics follow as
snake_case columns, rates as 0-1 fractions.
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
from urllib.parse import quote, unquote, urljoin, urlparse

from kit import ApiError, Connector, Context, ToolError, current

BASE = os.getenv("DV_API_URL", "https://data-reporting.doubleverify.com").rstrip("/")
REPORT_HOSTS = {h.strip() for h in os.getenv("DV_REPORT_HOSTS", "").split(",") if h.strip()} | {urlparse(BASE).hostname}
REQUEST_TYPE_ID = os.getenv("DV_REQUEST_TYPE_ID", "").strip()
REQUEST_TYPE = os.getenv("DV_REQUEST_TYPE", "Standard").strip().lower()
TIMEZONE = os.getenv("DV_TIMEZONE", "").strip()
RATE_SCALE = os.getenv("DV_RATE_SCALE", "percent").strip().lower()      # how plain rate numbers come: percent | ratio
POLL_S = float(os.getenv("DV_POLL_S", "5"))
MAX_DAYS = int(os.getenv("DV_MAX_DAYS", "365"))
META_TTL = float(os.getenv("DV_META_TTL_S", "600"))
PAGE = 500
_RID = r"[A-Za-z0-9-]{1,64}"
_RID_RE = re.compile(rf"^{_RID}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_REF = re.compile(rf"^({_RID}):(account|campaign|adset):([01])$")
_SAFE = "".join(chr(i) for i in range(32, 127) if chr(i) not in ",%" and not chr(i).isalnum())

c = Connector("doubleverify", "DoubleVerify", account_key="account_id",
              instructions="Read-only access to DoubleVerify: advertisers and verification reports (viewability, "
                           "brand suitability, fraud/SIVT, geo). DoubleVerify has no spend.")

LEVELS = ("account", "campaign", "adset")


def _key(label: str) -> str:
    """A dimension, metric or CSV header name, compared loosely: "Fraud/SIVT Incidents" -> "fraud sivt incidents"."""
    return re.sub(r"[^a-z0-9]+", " ", str(label).lower()).strip()


def _snake(label: str) -> str:
    return _key(label).replace(" ", "_")


# Dimension name (as _key) -> shared column. The first name the request type has is used.
DIMS = {
    "account_name": ["advertiser name", "advertiser"],
    "campaign_name": ["campaign name", "campaign"],
    "campaign_id": ["campaign id", "campaign code"],
    "adset_name": ["placement name", "placement"],
    "adset_id": ["placement code", "placement id"],
    "date": ["date"],
}
LEVEL_DIMS = {"account": ["account_name"], "campaign": ["account_name", "campaign_name", "campaign_id"],
              "adset": ["account_name", "campaign_name", "campaign_id", "adset_name", "adset_id"]}
NEEDED = {"account": "account_name", "campaign": "campaign_name", "adset": "adset_name"}
# Metric name (as _key) -> column. Only the ones the request type has are asked for.
METRICS = {
    "monitored ads": "impressions", "monitored impressions": "impressions",
    "measured impressions": "measured_impressions", "measurement rate": "measurement_rate",
    "viewable impressions": "viewable_impressions", "viewable rate": "viewability_rate",
    "brand suitable ads": "brand_suitable_ads", "brand suitable rate": "brand_suitable_rate",
    "brand suitability incidents": "brand_suitability_incidents",
    "brand suitability incident rate": "brand_suitability_incident_rate",
    "brand suitability blocks": "brand_suitability_blocks",
    "fraud sivt incidents": "fraud_sivt_incidents", "fraud sivt free rate": "fraud_sivt_free_rate",
    "fraud sivt blocks": "fraud_sivt_blocks", "fraud sivt block rate": "fraud_sivt_block_rate",
    "out of geo incidents": "out_of_geo_incidents", "out of geo rate": "out_of_geo_rate",
    "out of geo blocks": "out_of_geo_blocks", "in geo rate": "in_geo_rate",
    "authentic ads": "authentic_ads", "authentic rate": "authentic_rate",
    "incidents": "incidents", "incident rate": "incident_rate", "blocks": "blocks", "block rate": "block_rate",
}
COLUMNS = {**{n: col for col, names in DIMS.items() for n in names}, **METRICS}
_TEXT = set(DIMS) | {"account_id"}
_DONE = {"success", "succeeded", "completed", "complete", "done", "ready"}
_FAILED = {"failed", "failure", "error", "cancelled", "canceled", "expired", "rejected"}
_META: dict[str, tuple[float, dict[str, Any]]] = {}


def _aid(name: str) -> str:
    """Account id for an advertiser name: commas and % escaped so the id survives the comma-separated allow-list."""
    return quote(str(name).strip(), safe=_SAFE)


def _auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {current().token}", "Accept": "application/json"}


def _message(r: Any) -> str:
    if r.status_code == 401:
        return "the token was refused: it may have expired or been revoked, or lack Data API access"
    if r.status_code == 403:
        return "this token can't read that: check the Reporting Programs chosen for the token in Pinnacle"
    try:
        body = r.json()
    except ValueError:
        return (r.text or "").strip()[:200] or f"HTTP {r.status_code}"
    if isinstance(body, dict):
        errs = body.get("errors")
        if isinstance(errs, dict):                  # ASP.NET validation shape: {"errors": {"field": ["..."]}}
            for k, v in errs.items():
                if v:
                    return f"{k}: {v[0] if isinstance(v, list) else v}"[:300]
        if isinstance(errs, list) and errs:
            e = errs[0]
            return str(e.get("message") if isinstance(e, dict) else e)[:300]
        for k in ("message", "Message", "detail", "title", "error"):
            if body.get(k):
                return str(body[k])[:300]
    return f"HTTP {r.status_code}"


async def _send(method: str, path: str, *, retries: int = 3, **kw) -> Any:
    r = await c.request(method, f"{BASE}{path}", headers=_auth(), retries=retries,
                        ok=(400, 401, 403, 404, 409, 422), **kw)
    if r.status_code >= 400:
        raise ApiError(_message(r), r.status_code)
    return r


async def _api(method: str, path: str, **kw) -> Any:
    r = await _send(method, path, **kw)
    try:
        return r.json() if r.content else {}
    except ValueError:
        return r.text.strip()                       # some answers are a bare id or status


def _items(body: Any, *keys: str) -> list[Any]:
    """The list in an answer: the body itself, or under one of these keys."""
    if isinstance(body, list):
        return body
    if isinstance(body, dict):
        for k in keys + ("items", "data", "results", "value"):
            if isinstance(body.get(k), list):
                return body[k]
    return []


def _get(o: dict[str, Any], *keys: str) -> Any:
    low = {str(k).lower(): v for k, v in o.items()}
    for k in keys:
        if low.get(k.lower()) not in (None, ""):
            return low[k.lower()]
    return None


# ----------------------------------------------------------------------------- request type, dimensions, metrics
async def _meta() -> dict[str, Any]:
    """The request type used for reports and its dimension and metric ids by name (cached per token)."""
    tok = hashlib.sha256(current().token.encode()).hexdigest()
    hit = _META.get(tok)
    if hit and hit[0] > time.monotonic():
        return hit[1]
    if REQUEST_TYPE_ID:
        rt = REQUEST_TYPE_ID
    else:
        types = [t for t in _items(await _api("GET", "/requestTypes"), "requestTypes") if isinstance(t, dict)]
        named = [(str(_get(t, "id", "requestTypeId")), str(_get(t, "name", "displayName") or "")) for t in types]
        named = [(i, n) for i, n in named if i and i != "None"]
        pick = next((i for i, n in named if _key(n) == _key(REQUEST_TYPE)), None) or \
            next((i for i, n in named if _key(REQUEST_TYPE) in _key(n)), None) or \
            (named[0][0] if len(named) == 1 else None)
        if not pick:
            have = ", ".join(n for _, n in named) or "none"
            raise ToolError(f"DoubleVerify has no '{REQUEST_TYPE}' report type for this token (it has: {have}). "
                            "Set DV_REQUEST_TYPE or DV_REQUEST_TYPE_ID.")
        rt = pick
    dims_raw, mets_raw = await asyncio.gather(_api("GET", f"/requestTypes/{rt}/dimensions"),
                                              _api("GET", f"/requestTypes/{rt}/metrics"))

    def by_name(raw: Any, key: str) -> dict[str, int | str]:
        out: dict[str, int | str] = {}
        for d in _items(raw, key):
            if isinstance(d, dict):
                i, n = _get(d, "id", f"{key[:-1]}Id"), _get(d, "name", "displayName")
                if i is not None and n:
                    out.setdefault(_key(n), i)
        return out
    dims, mets = by_name(dims_raw, "dimensions"), by_name(mets_raw, "metrics")
    found = {col: next((dims[n] for n in names if n in dims), None) for col, names in DIMS.items()}
    metrics = {col: mets[n] for n, col in METRICS.items() if n in mets}
    if found["account_name"] is None:
        raise ToolError("DoubleVerify's report type has no Advertiser dimension, so advertisers can't be listed.")
    if "impressions" not in metrics:
        raise ToolError("DoubleVerify's report type has no Monitored Ads metric.")
    m = {"rt": rt, "dims": {k: v for k, v in found.items() if v is not None}, "metrics": metrics}
    _META[tok] = (time.monotonic() + META_TTL, m)
    return m


# ----------------------------------------------------------------------------- accounts
@c.tool()
async def list_accounts(ctx: Context) -> dict[str, Any]:
    """Every DoubleVerify advertiser this token can report on. id is the advertiser name (commas escaped)."""
    m = await _meta()
    did = m["dims"]["account_name"]
    names: list[str] = []
    for _ in range(50):
        page = await _api("GET", f"/requestTypes/{m['rt']}/dimensions/{did}/values",
                          params={"limit": PAGE, "offset": len(names)})
        got = _items(page, "values", "dimensionValues")
        for v in got:
            n = _get(v, "value", "name", "displayName") if isinstance(v, dict) else v
            names.append(str(n if n is not None else "").strip())
        total = _get(page, "total", "totalCount", "count") if isinstance(page, dict) else None
        if not got or (isinstance(total, int) and len(names) >= total) or (not isinstance(total, int) and len(got) < PAGE):
            break
    out = [{"id": _aid(n), "name": n, "currency": None, "timezone": TIMEZONE or None, "status": None,
            "request_type_id": str(m["rt"])} for n in dict.fromkeys(names) if n]
    out = c.only_allowed(sorted(out, key=lambda a: (a["name"].lower(), a["id"])))
    return {"accounts": out, "count": len(out)}


# ----------------------------------------------------------------------------- reports
def _num(name: str, v: str) -> Any:
    s = v.strip().replace(",", "")
    pct = s.endswith("%")
    try:
        f = float(s.rstrip("%").strip())
    except ValueError:
        return v.strip() or None
    if name.endswith("_rate"):
        return round(f / 100 if pct or RATE_SCALE == "percent" else f, 6)
    if name == "impressions" or name.endswith(("_impressions", "_incidents", "_blocks", "_ads")) or \
            name in ("incidents", "blocks"):
        return int(round(f))
    return round(f, 6)


def _day(v: str) -> str:
    """YYYY-MM-DD, YYYY/MM/DD or MM/DD/YYYY (US) to YYYY-MM-DD."""
    v = v.strip()
    m = re.match(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})", v)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})", v)
    if m:
        return f"{int(m.group(3)):04d}-{int(m.group(1)):02d}-{int(m.group(2)):02d}"
    return v


def parse_csv(text: str) -> tuple[list[str], list[dict[str, Any]]]:
    """The report CSV: a header row with dimension and metric names, then data rows. Returns (columns, rows)."""
    header: list[str] | None = None
    rows: list[dict[str, Any]] = []
    for rec in csv.reader(io.StringIO(text.lstrip("﻿"))):
        if not rec or not any(x.strip() for x in rec):
            continue
        if header is None:
            header = [COLUMNS.get(_key(h), _snake(h)) for h in rec]
            continue
        row: dict[str, Any] = {}
        for name, v in zip(header, rec):
            if name == "date":
                row[name] = _day(v)
            elif name in _TEXT:
                row[name] = v.strip()
            else:
                row[name] = _num(name, v)
        rows.append(row)
    return header or [], rows


async def _download(rid: str) -> str:
    """The report CSV. A redirect is followed only to an allowed report host."""
    url = f"{BASE}/requests/{rid}/data"
    api = urlparse(BASE).hostname
    for _ in range(3):
        h = {"Accept": "text/csv", "Accept-Encoding": "gzip"}
        if urlparse(url).hostname == api:
            h["Authorization"] = _auth()["Authorization"]        # the token goes to the API host only
        r = await c.request("GET", url, headers=h, ok=(301, 302, 303, 307, 308, 400, 401, 403, 404, 410))
        if r.status_code in (301, 302, 303, 307, 308):
            nxt = urljoin(url, r.headers.get("location", ""))
            u = urlparse(nxt)
            local = u.hostname in ("127.0.0.1", "localhost")
            if u.hostname not in REPORT_HOSTS or not (u.scheme == "https" or (u.scheme == "http" and local)):
                raise ToolError("DoubleVerify sent a report link venxr doesn't download from.")
            url = nxt
            continue
        if r.status_code >= 400:
            raise ApiError("couldn't download the report: " + _message(r), r.status_code)
        return r.content.decode("utf-8-sig", errors="replace")
    raise ToolError("DoubleVerify kept redirecting the report download.")


def _shape(cols: list[str], raw: list[dict[str, Any]], level: str, by_day: bool,
           accounts: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    if "account_name" not in cols and len(accounts) > 1:
        raise ToolError("DoubleVerify's report has no Advertiser column, so advertisers can't be told apart.")
    if by_day and "date" not in cols:
        raise ToolError("DoubleVerify's report has no Date column, so it can't give rows per day.")
    only = next(iter(accounts)) if len(accounts) == 1 else ""
    rows: list[dict[str, Any]] = []
    for r in raw:
        name = str(r.get("account_name") or "").strip()
        if not name and "account_name" in cols:
            continue                                # a totals row
        aid = _aid(name) if name else only
        if aid not in accounts:
            raise ToolError("The report included advertisers that weren't asked for.")
        out: dict[str, Any] = {"account_id": aid, "account_name": name or accounts[aid].get("name")}
        if by_day:
            out["date"] = r.get("date")
        if level in ("campaign", "adset"):
            out["campaign_id"] = str(r.get("campaign_id") or r.get("campaign_name") or "")
            out["campaign_name"] = r.get("campaign_name")
        if level == "adset":
            out["adset_id"] = str(r.get("adset_id") or r.get("adset_name") or "")
            out["adset_name"] = r.get("adset_name")
        for k, v in r.items():
            if k not in _TEXT and v is not None:
                out[k] = v
        rows.append(out)
    rows.sort(key=lambda x: (x["account_id"], str(x.get("date") or ""), str(x.get("campaign_id") or ""),
                             str(x.get("adset_id") or "")))
    return rows


def _status(body: Any) -> str:
    if isinstance(body, dict):
        s = _get(body, "status", "state", "requestStatus")
        if isinstance(s, dict):
            s = _get(s, "name", "status", "value")
        return str(s or "")
    return str(body or "").strip().strip('"')


async def _wait(rid: str, level: str, by_day: bool, accounts: dict[str, dict[str, Any]],
                wait_s: float) -> dict[str, Any]:
    ref = f"{rid}:{level}:{int(by_day)}"
    end = min(current().left() - 10, max(0.0, wait_s))
    t0 = asyncio.get_running_loop().time()
    while True:
        try:
            state = _status(await _api("GET", f"/requests/{rid}/status"))
        except ApiError as e:
            if e.status == 404:
                raise ToolError("DoubleVerify doesn't know this report any more. Run it again.") from None
            raise
        if state.lower().replace(" ", "") in _DONE:
            cols, raw = parse_csv(await _download(rid))
            rows = _shape(cols, raw, level, by_day, accounts)
            return c.rows_out(rows, status="done", report_ref=ref, level=level, currency=None)
        if state.lower().replace(" ", "") in _FAILED:
            raise ToolError("DoubleVerify couldn't build this report. Try fewer advertisers or a shorter "
                            "date range.")
        if asyncio.get_running_loop().time() - t0 + POLL_S > end:
            return {"status": "running", "report_ref": ref, "state": state or "Pending",
                    "note": "DoubleVerify is still building this report. Collect it later with "
                            "get_report(report_ref)."}
        await asyncio.sleep(POLL_S)


def _accounts(accounts: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for a in accounts or []:
        if not isinstance(a, dict):
            raise ToolError("accounts must be the account objects list_accounts returned.")
        aid = c.allow(a.get("id"))
        if "," in aid or len(aid) > 300:
            raise ToolError(f"'{aid[:60]}' isn't a DoubleVerify advertiser id from list_accounts.")
        out[aid] = a
    if not out:
        raise ToolError("Which advertisers? Pass accounts from list_accounts.")
    if len(out) > 50:
        raise ToolError("Up to 50 advertisers per report.")
    return out


@c.tool(deadline_arg="deadline")
async def run_report(ctx: Context, accounts: list[dict[str, Any]], start_date: str, end_date: str,
                     level: str = "campaign", by_day: bool = False, wait_s: float = 40,
                     deadline: float | None = None) -> dict[str, Any]:
    """Run a DoubleVerify verification report for these advertisers (the account objects from list_accounts) and
    wait up to wait_s. level: account (advertiser), campaign or adset (placement). impressions = monitored ads;
    rates are 0-1. Returns rows when it's done, otherwise {status: running, report_ref}."""
    accs = _accounts(accounts)
    if level not in LEVELS:
        raise ToolError("level must be account (advertiser), campaign or adset (placement).")
    for d in (start_date, end_date):
        if not _DATE.match(str(d)):
            raise ToolError(f"'{d}' isn't a YYYY-MM-DD date.")
    try:
        span = (date.fromisoformat(end_date) - date.fromisoformat(start_date)).days + 1
    except ValueError:
        raise ToolError("That isn't a real date.") from None
    if span < 1 or span > MAX_DAYS:
        raise ToolError(f"The date range must be 1 to {MAX_DAYS} days, start before end.")
    m = await _meta()
    if NEEDED[level] not in m["dims"]:
        raise ToolError(f"DoubleVerify's report type can't break results down by {level}.")
    if by_day and "date" not in m["dims"]:
        raise ToolError("DoubleVerify's report type has no Date dimension.")
    names = [unquote(a) for a in accs]
    dims: list[dict[str, Any]] = [{"ID": m["dims"]["account_name"], "includeInReport": True,
                                   "filterValues": names, "includeFilterValues": True}]
    for col in LEVEL_DIMS[level][1:] + (["date"] if by_day else []):
        if col in m["dims"]:
            dims.append({"ID": m["dims"][col], "includeInReport": True})
    body: dict[str, Any] = {"requestType": int(m["rt"]) if str(m["rt"]).isdigit() else m["rt"],
                            "dateRange": {"from": start_date, "to": end_date}, "dimensions": dims,
                            "metrics": [{"ID": i, "includeInReport": True} for i in m["metrics"].values()]}
    if TIMEZONE:
        body["timeZone"] = TIMEZONE
    got = await _api("POST", "/requests", json=body)
    rid = str((_get(got, "id", "requestId", "reportRequestId") if isinstance(got, dict) else got) or "").strip('"')
    if not _RID_RE.match(rid):
        raise ToolError("DoubleVerify didn't start the report.")
    return await _wait(rid, level, by_day, accs, wait_s)


@c.tool(deadline_arg="deadline")
async def get_report(ctx: Context, report_ref: str, accounts: list[dict[str, Any]], wait_s: float = 40,
                     deadline: float | None = None) -> dict[str, Any]:
    """Wait for a report started with run_report (its report_ref and the same accounts)."""
    mt = _REF.match(str(report_ref or ""))
    if not mt:
        raise ToolError("report_ref isn't one this connector gave out.")
    accs = _accounts(accounts)
    return await _wait(mt.group(1), mt.group(2), mt.group(3) == "1", accs, wait_s)


def main() -> None:
    c.run(8000)


if __name__ == "__main__":
    main()
