"""Display & Video 360 connector (MCP server). Read-only.

Tools:
- list_advertisers: the advertisers this login can read, across its partners (Display & Video 360 API)
- run_report: start an offline report (Bid Manager API: create a one-time query, run it) and wait for it up to
  `wait_s`; returns the rows, or {status: "running", report_ref} to collect later. It can be kept to some campaigns,
  insertion orders, line items or creatives, and go down to the creative under each line item
- get_report: wait for a report started earlier (report_ref) and return its rows when it's done
- get_setup: campaigns, line items and their creatives as they are set up, in the shared setup shape (kit/setup.py)
  for QC

DV360 reports are asynchronous and can take minutes. The connector never holds a request open longer than the
caller asked; the backend finishes long ones in a background job and posts back to the chat.
Rows use venxr's shared column names (account_id = advertiser id, date, spend, impressions, clicks, conversions).
"""
from __future__ import annotations

import asyncio
import csv
import io
import os
import re
import sys
from datetime import date, timedelta
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlparse

from kit import ApiError, Connector, Context, ToolError, current, short
from kit import countries as K
from kit import describe as D
from kit import setup as S

DV = os.getenv("DV360_BASE", "https://displayvideo.googleapis.com").rstrip("/")
DBM = os.getenv("DBM_BASE", "https://doubleclickbidmanager.googleapis.com").rstrip("/")
REPORT_HOSTS = {h.strip() for h in os.getenv("DV360_REPORT_HOSTS", "storage.googleapis.com").split(",") if h.strip()}
POLL_S = float(os.getenv("DV360_POLL_S", "5"))
_ID = re.compile(r"^\d{1,20}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_METRIC = re.compile(r"^METRIC_[A-Z0-9_]{2,80}$")
_REF = re.compile(r"^(\d{1,20}):(\d{1,20})$")

c = Connector("dv360", "Display & Video 360", account_key="account_id",
              instructions="Read-only access to Display & Video 360: advertisers and offline performance reports.")

LEVELS = {
    "advertiser": ["FILTER_ADVERTISER", "FILTER_ADVERTISER_NAME", "FILTER_ADVERTISER_CURRENCY"],
    "campaign": ["FILTER_ADVERTISER", "FILTER_ADVERTISER_NAME", "FILTER_ADVERTISER_CURRENCY", "FILTER_MEDIA_PLAN",
                 "FILTER_MEDIA_PLAN_NAME"],
    "insertion_order": ["FILTER_ADVERTISER", "FILTER_ADVERTISER_NAME", "FILTER_ADVERTISER_CURRENCY",
                        "FILTER_MEDIA_PLAN", "FILTER_MEDIA_PLAN_NAME", "FILTER_INSERTION_ORDER",
                        "FILTER_INSERTION_ORDER_NAME"],
    "line_item": ["FILTER_ADVERTISER", "FILTER_ADVERTISER_NAME", "FILTER_ADVERTISER_CURRENCY", "FILTER_MEDIA_PLAN",
                  "FILTER_MEDIA_PLAN_NAME", "FILTER_INSERTION_ORDER", "FILTER_INSERTION_ORDER_NAME",
                  "FILTER_LINE_ITEM", "FILTER_LINE_ITEM_NAME", "FILTER_LINE_ITEM_TYPE"],
}
LEVELS["creative"] = LEVELS["line_item"] + ["FILTER_CREATIVE_ID", "FILTER_CREATIVE"]     # a creative under each line item
NARROW_MAX = 500                    # ids of one kind a report is kept to (ID_FILTERS)
# the dimensions a REACH report takes (catalog.py REPORTS["REACH"]): no line item type, no creative
REACH_GROUPS = frozenset({"FILTER_ADVERTISER", "FILTER_ADVERTISER_NAME", "FILTER_ADVERTISER_CURRENCY",
                          "FILTER_MEDIA_PLAN", "FILTER_MEDIA_PLAN_NAME", "FILTER_INSERTION_ORDER",
                          "FILTER_INSERTION_ORDER_NAME", "FILTER_LINE_ITEM", "FILTER_LINE_ITEM_NAME"})
METRICS = ["METRIC_IMPRESSIONS", "METRIC_CLICKS", "METRIC_TOTAL_CONVERSIONS", "METRIC_REVENUE_ADVERTISER",
           "METRIC_MEDIA_COST_ADVERTISER", "METRIC_BILLABLE_IMPRESSIONS"]
# CSV header (as DV360 writes it) -> shared column name. Anything else becomes snake_case of its header.
COLUMNS = {
    "advertiser id": "account_id", "advertiser": "account_name", "advertiser currency": "currency",
    "date": "date", "campaign id": "campaign_id", "campaign": "campaign_name",
    "insertion order id": "insertion_order_id", "insertion order": "insertion_order_name",
    "line item id": "line_item_id", "line item": "line_item_name", "line item type": "line_item_type",
    "impressions": "impressions", "clicks": "clicks", "total conversions": "conversions",
    "revenue (adv currency)": "spend", "media cost (advertiser currency)": "media_cost",
    "billable impressions": "billable_impressions",
    # a REACH report (Bid Manager's METRIC_UNIQUE_REACH_* columns)
    "unique reach: impression reach": "reach", "unique reach: average impression frequency": "frequency",
    "unique reach: click reach": "click_reach", "unique reach: total reach": "total_reach",
    "unique reach: viewable impression reach": "viewable_reach",
    # metrics and dimensions the analysis tools ask for (dv360/analysis.py), by Bid Manager's display names
    "starts (video)": "video_starts", "first-quartile views (video)": "video_q1", "midpoint views (video)": "video_midpoints",
    "third-quartile views (video)": "video_q3", "complete views (video)": "video_completions", "trueview: views": "views",
    "active view: measurable impressions": "measurable_impressions",
    "active view: viewable impressions": "viewable_impressions",
    "post-click conversions": "post_click_conversions", "post-view conversions": "post_view_conversions",
    "cm360 post-click revenue": "post_click_revenue", "cm360 post-view revenue": "post_view_revenue",
    "floodlight activity id": "floodlight_activity_id", "floodlight activity": "floodlight_activity",
    "inventory source id": "inventory_source_id", "inventory source": "inventory_source",
}
# DV360 spells "Advertiser Currency" both in full and as "Adv Currency" in its report headers: both read the same.
COLUMNS = {re.sub(r"\s+", " ", k.replace("advertiser currency", "adv currency")): v for k, v in COLUMNS.items()}
_INT = {"impressions", "clicks", "billable_impressions", "reach", "click_reach", "total_reach", "viewable_reach",
        "video_starts", "video_q1", "video_midpoints", "video_q3", "video_completions", "views", "measurable_impressions",
        "viewable_impressions"}
_TEXT = {"account_id", "account_name", "currency", "date", "campaign_id", "campaign_name", "insertion_order_id",
         "insertion_order_name", "line_item_id", "line_item_name", "line_item_type", "creative_id", "creative",
         # breakdowns whose values can look like numbers (an hour, a postal code, an age range): never added up
         "time_of_day", "day_of_week", "zip_code", "postal_code", "age", "gender", "country", "region", "city", "week", "month",
         "floodlight_activity", "inventory_source"}


def _auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {current().token}"}


@c.tool()
async def list_advertisers(ctx: Context) -> dict[str, Any]:
    """Every DV360 advertiser this login can read, with its partner, currency and status."""
    partners: list[dict[str, Any]] = []
    tok = None
    for _ in range(20):
        page = await c.json("GET", f"{DV}/v4/partners", headers=_auth(),
                            params={"pageSize": 100, **({"pageToken": tok} if tok else {})})
        partners += page.get("partners") or []
        tok = page.get("nextPageToken")
        if not tok:
            break
    out: list[dict[str, Any]] = []
    sem = asyncio.Semaphore(4)

    async def per_partner(p: dict[str, Any]) -> None:
        pid = str(p.get("partnerId") or "")
        t = None
        async with sem:
            for _ in range(50):
                try:
                    page = await c.json("GET", f"{DV}/v4/advertisers", headers=_auth(),
                                        params={"partnerId": pid, "pageSize": 200, **({"pageToken": t} if t else {})})
                except ApiError as e:
                    if e.status in (401,):
                        raise
                    current().notes.append(f"Partner {p.get('displayName') or pid}: {e}")
                    return
                for a in page.get("advertisers") or []:
                    g = a.get("generalConfig") or {}
                    out.append({"id": str(a.get("advertiserId")), "name": a.get("displayName"),
                                "partner_id": pid, "partner_name": p.get("displayName"),
                                "currency": g.get("currencyCode"), "timezone": g.get("timeZone"),
                                "status": a.get("entityStatus")})
                t = page.get("nextPageToken")
                if not t:
                    return
    await asyncio.gather(*(per_partner(p) for p in partners[:100]))
    out = c.only_allowed(sorted(out, key=lambda a: (str(a.get("partner_name")), str(a.get("name")))))
    return {"advertisers": out, "count": len(out)}


def _ymd(d: str) -> dict[str, int]:
    x = date.fromisoformat(d)
    return {"year": x.year, "month": x.month, "day": x.day}


def _val(name: str, v: str) -> Any:
    v = (v or "").strip()
    if name == "date":
        return v.replace("/", "-")
    if name in _TEXT or name.endswith(("_id", "_name")):       # ids stay text: a creative id is never 70011115.0
        return v
    try:
        f = float(v.replace(",", ""))
    except ValueError:
        return v
    return int(f) if name in _INT else round(f, 4)


def _snake(h: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", h.lower()).strip("_")


def _column(h: str) -> str:
    return COLUMNS.get(re.sub(r"\s+", " ", h.strip().lower().replace("advertiser currency", "adv currency")), _snake(h))


def parse_csv(text: str, need: tuple[str, ...] = ("account_id", "spend")) -> list[dict[str, Any]]:
    """DV360 CSV: a header row, data rows, then a totals row (no advertiser) and a blank line with report notes.
    need: the columns a report must have to be read at all (a reach report has no cost column)."""
    rows: list[dict[str, Any]] = []
    reader = csv.reader(io.StringIO(text))
    header: list[str] | None = None
    for rec in reader:
        if not rec or not any(x.strip() for x in rec):
            if header is not None:
                break                               # the notes after the data
            continue
        if header is None:
            header = [_column(h) for h in rec]
            if any(n not in header for n in need):        # a report without them is never read as zero spend or zero reach
                raise ToolError("DV360 sent a report without the advertiser id or the cost column, so venxr can't read it safely."
                                if "spend" in need else f"DV360 sent a report without {', '.join(n for n in need if n not in header)}, "
                                "so venxr can't read it safely.")
            continue
        row = {name: _val(name, v) for name, v in zip(header, rec)}
        if "account_id" in header and not str(row.get("account_id") or "").strip():
            continue                                # the totals row
        if "account_id" not in header and not str(rec[0]).strip():
            continue                                # a report without an advertiser column: its totals row starts empty
        rows.append(row)
    return rows


async def _download(url: str) -> str:
    u = urlparse(url)
    if u.scheme not in ("https", "http") or u.hostname not in REPORT_HOSTS or (u.scheme == "http" and u.hostname not in ("127.0.0.1", "localhost")):
        raise ToolError("DV360 sent a report link venxr doesn't download from.")
    r = await c.request("GET", url)
    return r.content.decode("utf-8-sig", errors="replace")


async def _check(qid: str, rid: str, advertisers: set[str] | None,
                 need: tuple[str, ...] = ("account_id", "spend"), keep: bool = False) -> tuple[str, list[dict[str, Any]] | None]:
    """One look at a report: (state, its rows when DONE). FAILED is an error in words. A query venxr made is deleted
    once read; keep: a report saved by people (run_saved_report) is never deleted."""
    ref = f"{qid}:{rid}"
    rep = await c.json("GET", f"{DBM}/v2/queries/{qid}/reports/{rid}", headers=_auth())
    meta = rep.get("metadata") or {}
    state = (meta.get("status") or {}).get("state", "") or "QUEUED"
    if state == "FAILED":
        raise ToolError("DV360 couldn't build this report. Try fewer advertisers or a shorter date range.")
    if state != "DONE":
        return state, None
    path = meta.get("googleCloudStoragePath") or ""
    text = await _download(path) if path else ""
    rows = parse_csv(text, need) if text else []
    # what DV360 sent, for an empty answer: an empty file and a header with no rows are told apart in the log
    c.log.info("report %s: %d bytes, %d lines, %d rows", ref, len(text), text.count("\n"), len(rows))
    if advertisers is not None:
        stray = {str(r["account_id"]) for r in rows if r.get("account_id") not in (None, "")} - advertisers
        if stray:
            raise ToolError("The report included advertisers that weren't asked for.")
    for r in rows:
        if r.get("account_id") not in (None, ""):
            r["account_id"] = str(r["account_id"])
    if not keep:
        try:
            await c.request("DELETE", f"{DBM}/v2/queries/{qid}", headers=_auth(), retries=0)
        except (ApiError, TimeoutError):
            pass                            # a leftover one-time query is harmless
    return state, rows


async def _wait(qid: str, rid: str, wait_s: float, advertisers: set[str] | None,
                need: tuple[str, ...] = ("account_id", "spend"), keep: bool = False) -> dict[str, Any]:
    ref = f"{qid}:{rid}"
    end = min(current().left() - 10, max(0.0, wait_s))
    t0 = asyncio.get_running_loop().time()
    while True:
        state, rows = await _check(qid, rid, advertisers, need, keep)
        if rows is not None:
            cur = sorted({str(r.get("currency")) for r in rows if r.get("currency")})
            return c.rows_out(rows, status="done", report_ref=ref, currency=cur[0] if len(cur) == 1 else None)
        if asyncio.get_running_loop().time() - t0 + POLL_S > end:
            return {"status": "running", "report_ref": ref, "state": state,
                    "note": "DV360 is still building this report. Collect it later with get_report(report_ref)."}
        await asyncio.sleep(POLL_S)


# A report's own breakdowns (run_table): a word -> the Bid Manager dimensions it adds. Any other Bid Manager dimension
# (FILTER_...) may be asked by name, like extra metrics (METRIC_...).
TABLES = {"by_device": ["FILTER_DEVICE_TYPE"], "by_country": ["FILTER_COUNTRY"],
          "by_region": ["FILTER_REGION", "FILTER_REGION_NAME"], "by_city": ["FILTER_CITY", "FILTER_CITY_NAME"],
          "by_exchange": ["FILTER_EXCHANGE_ID", "FILTER_EXCHANGE"],
          "by_inventory_source": ["FILTER_INVENTORY_SOURCE", "FILTER_INVENTORY_SOURCE_NAME"],
          "by_site": ["FILTER_APP_URL"], "by_creative": ["FILTER_CREATIVE_ID", "FILTER_CREATIVE"],
          "by_environment": ["FILTER_PAGE_LAYOUT"], "by_position": ["FILTER_POSITION_IN_CONTENT"],
          "by_age": ["FILTER_AGE"], "by_gender": ["FILTER_GENDER"], "by_os": ["FILTER_OS"],
          "by_browser": ["FILTER_BROWSER"], "by_day_of_week": ["FILTER_DAY_OF_WEEK"], "by_hour": ["FILTER_TIME_OF_DAY"]}
_FILTER = re.compile(r"^FILTER_[A-Z0-9_]{2,80}$")
ID_FILTERS = (("campaign_ids", "FILTER_MEDIA_PLAN"), ("insertion_order_ids", "FILTER_INSERTION_ORDER"),
              ("line_item_ids", "FILTER_LINE_ITEM"), ("creative_ids", "FILTER_CREATIVE_ID"))


HISTORY_DAYS = 729          # Bid Manager refuses standard reports for dates more than two years ago


def _check_dates(start_date: str, end_date: str) -> str:
    """The start date to ask for: a start older than DV360 keeps is moved to the oldest day it reports (and said)."""
    for d in (start_date, end_date):
        if not _DATE.match(str(d)):
            raise ToolError(f"'{d}' isn't a YYYY-MM-DD date.")
    if end_date < start_date:
        raise ToolError("end_date is before start_date.")
    oldest = (date.today() - timedelta(days=HISTORY_DAYS)).isoformat()
    if end_date < oldest:
        raise ToolError(f"DV360 reports only cover the last two years (from {oldest}); this range is older.")
    if start_date < oldest:
        current().notes.append(f"DV360 reports only cover the last two years, so this covers {oldest} to {end_date}, "
                               f"not from {start_date}.")
        return oldest
    return start_date


async def _start(ids: list[str], start_date: str, end_date: str, level: str, by_day: bool, metrics: list[str] | None,
                 dims: list[str], only: dict[str, list[str] | None], wait_s: float) -> dict[str, Any]:
    """Create and run a one-time Bid Manager query, then wait up to wait_s for it (_wait)."""
    qid, rid = await _create(ids, start_date, end_date, level, by_day, metrics, dims, only)
    return await _wait(qid, rid, wait_s, set(ids))


async def _create(ids: list[str], start_date: str, end_date: str, level: str, by_day: bool, metrics: list[str] | None,
                  dims: list[str], only: dict[str, list[str] | None], kind: str = "STANDARD",
                  base: list[str] | None = None) -> tuple[str, str]:
    """Create and run a one-time Bid Manager query (kind: STANDARD or REACH); its (queryId, reportId).
    base: the metrics it always has (a REACH report has its own)."""
    if level not in LEVELS:
        raise ToolError("level must be advertiser, campaign, insertion_order, line_item or creative.")
    start_date = _check_dates(start_date, end_date)
    mets = list(dict.fromkeys((METRICS if base is None else base) + [m for m in (metrics or []) if _METRIC.match(str(m))]))
    group = list(dict.fromkeys(LEVELS[level] + dims + (["FILTER_DATE"] if by_day else [])))
    if kind == "REACH":                 # a reach report takes fewer dimensions: only those it lists
        group = [g for g in group if g in REACH_GROUPS]
    flt = [{"type": "FILTER_ADVERTISER", "value": i} for i in ids]
    for arg, ftype in ID_FILTERS:
        kept_ids = _nums(list(dict.fromkeys(only.get(arg) or [])), arg.removesuffix("_ids").replace("_", " "))
        if len(kept_ids) > NARROW_MAX:
            raise ToolError(f"{arg} must be up to {NARROW_MAX} numeric DV360 ids.")
        flt += [{"type": ftype, "value": v} for v in kept_ids]
    body = {"metadata": {"title": f"venxr {level} {start_date}..{end_date}", "format": "CSV",
                         "dataRange": {"range": "CUSTOM_DATES", "customStartDate": _ymd(start_date),
                                       "customEndDate": _ymd(end_date)}},
            "params": {"type": kind, "groupBys": group, "metrics": mets, "filters": flt},
            "schedule": {"frequency": "ONE_TIME"}}
    q = await c.json("POST", f"{DBM}/v2/queries", headers=_auth(), json=body)
    qid = str(q.get("queryId") or "")
    rep = await c.json("POST", f"{DBM}/v2/queries/{qid}:run", headers=_auth(), params={"synchronous": "false"},
                       json={})
    rid = str((rep.get("key") or {}).get("reportId") or "")
    if not (qid and rid):
        raise ToolError("DV360 didn't start the report.")
    return qid, rid


def _advertisers(advertiser_ids: list[str]) -> list[str]:
    ids = [c.allow(a) for a in dict.fromkeys(str(x).strip() for x in advertiser_ids or [])]
    if not ids:
        raise ToolError("Which advertisers? Pass advertiser_ids.")
    if len(ids) > 100 or any(not _ID.match(i) for i in ids):
        raise ToolError("advertiser_ids must be up to 100 numeric DV360 advertiser ids.")
    return ids


@c.tool(deadline_arg="deadline")
async def run_report(ctx: Context, advertiser_ids: list[str], start_date: str, end_date: str,
                     level: str = "advertiser", by_day: bool = False, metrics: list[str] | None = None,
                     campaign_ids: list[str] | None = None, insertion_order_ids: list[str] | None = None,
                     line_item_ids: list[str] | None = None, creative_ids: list[str] | None = None,
                     wait_s: float = 40, deadline: float | None = None) -> dict[str, Any]:
    """Start a DV360 report for these advertisers and wait up to wait_s for it. level: advertiser, campaign,
    insertion_order, line_item or creative (each creative under each line item it ran in). campaign_ids,
    insertion_order_ids, line_item_ids, creative_ids keep it to those. Extra metrics use Bid Manager names
    (METRIC_...). Returns rows when it's done, otherwise {status: running, report_ref}."""
    ids = _advertisers(advertiser_ids)
    return await _start(ids, start_date, end_date, level, by_day, metrics, [],
                        {"campaign_ids": campaign_ids, "insertion_order_ids": insertion_order_ids,
                         "line_item_ids": line_item_ids, "creative_ids": creative_ids}, wait_s)


@c.tool(deadline_arg="deadline")
async def run_table(ctx: Context, account_id: str, table: str, start_date: str | None = None,
                    end_date: str | None = None, level: str = "campaign", by_day: bool = False,
                    dimensions: list[str] | None = None, metrics: list[str] | None = None,
                    campaign_ids: list[str] | None = None, insertion_order_ids: list[str] | None = None,
                    line_item_ids: list[str] | None = None, report_ref: str | None = None, wait_s: float = 40,
                    deadline: float | None = None) -> dict[str, Any]:
    """One advertiser's delivery split by something the shared report doesn't split by. table: by_device,
    by_country, by_region, by_city, by_exchange, by_inventory_source, by_site (app or URL), by_creative,
    by_environment (web, app...), by_position (in-stream, out-stream...), by_age, by_gender, by_os, by_browser,
    by_day_of_week, by_hour, or custom (dimensions: Bid Manager FILTER_... names).
    level: advertiser, campaign (default), insertion_order or line_item; by_day: a row a day; the id lists keep
    only those. DV360 builds it in the background: an answer {status: running, report_ref} is collected by
    calling again with that report_ref (same account and table)."""
    aid = c.allow(account_id)
    if report_ref:
        m = _REF.match(str(report_ref))
        if not m:
            raise ToolError("report_ref isn't one this connector gave out.")
        return await _wait(m.group(1), m.group(2), wait_s, {aid})
    if table == "custom":
        dims = [str(d).strip().upper() for d in dimensions or []]
        if not dims or any(not _FILTER.match(d) for d in dims):
            raise ToolError("A custom table needs dimensions: Bid Manager names such as FILTER_DEVICE_TYPE.")
    elif table in TABLES:
        dims = TABLES[table] + [str(d).strip().upper() for d in dimensions or [] if _FILTER.match(str(d).strip().upper())]
    else:
        raise ToolError(f"table is one of {', '.join([*TABLES, 'custom'])}.")
    if not (start_date and end_date):
        raise ToolError("Pass start_date and end_date (YYYY-MM-DD).")
    if level not in ("advertiser", "campaign", "insertion_order", "line_item"):
        raise ToolError("level must be advertiser, campaign, insertion_order or line_item.")
    return await _start([aid], start_date, end_date, level, by_day, metrics, dims,
                        {"campaign_ids": campaign_ids, "insertion_order_ids": insertion_order_ids,
                         "line_item_ids": line_item_ids}, wait_s)


# ----------------------------------------------------------------------------- reach (Bid Manager REACH reports)
REACH_METRICS = ["METRIC_UNIQUE_REACH_IMPRESSION_REACH", "METRIC_UNIQUE_REACH_AVERAGE_IMPRESSION_FREQUENCY",
                 "METRIC_UNIQUE_REACH_CLICK_REACH", "METRIC_UNIQUE_REACH_TOTAL_REACH",
                 "METRIC_UNIQUE_REACH_VIEWABLE_IMPRESSION_REACH"]
REACH_NEED = ("account_id", "reach")
_MANY_REF = re.compile(r"^(?:[a-z0-9_]+=\d{1,20}:\d{1,20};){1,20}end=\d{4}-\d{2}-\d{2}$")
CURVE_DAYS = (1, 3, 7, 14, 21, 30, 45, 60, 90)      # the windows a curve can be measured over, all ending on one day
PROJECT = (1.25, 1.5, 2.0, 3.0)                     # how far a curve is carried past what was bought


@c.tool(deadline_arg="deadline")
async def get_reach(ctx: Context, account_id: str, start_date: str | None = None, end_date: str | None = None,
                    level: str = "advertiser", campaign_ids: list[str] | None = None,
                    insertion_order_ids: list[str] | None = None, line_item_ids: list[str] | None = None,
                    report_ref: str | None = None, wait_s: float = 40, deadline: float | None = None) -> dict[str, Any]:
    """Unique reach as DV360 measured it over a period (Bid Manager REACH report): reach (people reached by
    impressions), frequency (average impressions per person), click_reach, total_reach and viewable_reach, per
    advertiser, campaign, insertion_order or line_item (level). Unique reach doesn't add up across days or objects:
    ask for the whole period at the level wanted. The id lists keep only those. DV360 builds it in the background:
    {status: running, report_ref} is collected by calling again with that report_ref (same account)."""
    aid = c.allow(account_id)
    if report_ref:
        m = _REF.match(str(report_ref))
        if not m:
            raise ToolError("report_ref isn't one this connector gave out.")
        return await _wait(m.group(1), m.group(2), wait_s, {aid}, REACH_NEED)
    if not (start_date and end_date):
        raise ToolError("Pass start_date and end_date (YYYY-MM-DD).")
    qid, rid = await _create([aid], start_date, end_date, level, False, None, [],
                             {"campaign_ids": campaign_ids, "insertion_order_ids": insertion_order_ids,
                              "line_item_ids": line_item_ids}, kind="REACH", base=REACH_METRICS)
    return await _wait(qid, rid, wait_s, {aid}, REACH_NEED)


def _fit(points: list[tuple[float, float]]) -> float | None:
    """The audience a reach curve tends to: A in reach = A * (1 - e^(-impressions / A)), fitted to the measured points
    by least squares (a search over A from the largest reach measured to 1,000 times it)."""
    import math
    pts = [(i, r) for i, r in points if i > 0 and r > 0]
    if len(pts) < 2:
        return None
    lo, hi = max(r for _, r in pts), max(r for _, r in pts) * 1000

    def err(a: float) -> float:
        return sum((r - a * (1 - math.exp(-i / a))) ** 2 for i, r in pts)
    a, b = math.log(lo), math.log(hi)                      # golden-section search on log A
    g = (math.sqrt(5) - 1) / 2
    for _ in range(80):
        x1, x2 = b - g * (b - a), a + g * (b - a)
        if err(math.exp(x1)) <= err(math.exp(x2)):
            b = x2
        else:
            a = x1
    return math.exp((a + b) / 2)


@c.tool(deadline_arg="deadline")
async def reach_curve(ctx: Context, account_id: str, end_date: str | None = None, start_date: str | None = None,
                      max_days: int = 90, points: int = 6,
                      campaign_ids: list[str] | None = None, insertion_order_ids: list[str] | None = None,
                      line_item_ids: list[str] | None = None, report_ref: str | None = None, wait_s: float = 60,
                      deadline: float | None = None) -> dict[str, Any]:
    """A reach curve from this advertiser's own history: unique reach, impressions and spend over windows of growing
    length ending on end_date (default yesterday): 1, 3, 7, 14, 30... days, up to max_days (90 at most; or from
    start_date), points windows (2 to 9). A curve reach = audience * (1 - e^(-impressions / audience)) is fitted:
    audience_ceiling is where reach levels off; projected rows carry it to 1.25, 1.5, 2 and 3 times the longest
    window's impressions and spend. Rows: kind actual (measured) or projected (the curve's estimate, not DV360's
    forecast). The id lists keep only those campaigns, insertion orders or line items. DV360 builds the reports in
    the background: {status: running, report_ref} is collected by calling again with that report_ref."""
    import math
    aid = c.allow(account_id)
    if report_ref:
        if not _MANY_REF.match(str(report_ref)):
            raise ToolError("report_ref isn't one this connector gave out.")
        parts = dict(x.split("=", 1) for x in str(report_ref).split(";"))
        end = parts.pop("end")
        refs = {k: tuple(v.split(":")) for k, v in parts.items()}
    else:
        end = str(end_date or (date.today() - timedelta(days=1)).isoformat())
        if not _DATE.match(end):
            raise ToolError(f"'{end}' isn't a YYYY-MM-DD date.")
        most = max(1, min(int(max_days), 90))
        if start_date:
            if not _DATE.match(str(start_date)) or str(start_date) > end:
                raise ToolError("start_date is a YYYY-MM-DD date on or before end_date.")
            most = max(1, min((date.fromisoformat(end) - date.fromisoformat(str(start_date))).days + 1, 90))
        n = max(2, min(int(points), len(CURVE_DAYS)))
        days = [d for d in CURVE_DAYS if d <= most]
        days = days if len(days) <= n else [days[round(k * (len(days) - 1) / (n - 1))] for k in range(n)]
        if len(days) < 2:
            raise ToolError("A curve needs at least two windows: pass max_days of 3 or more.")
        only = {"campaign_ids": campaign_ids, "insertion_order_ids": insertion_order_ids, "line_item_ids": line_item_ids}
        first = (date.fromisoformat(end) - timedelta(days=max(days) - 1)).isoformat()
        refs = {"std": await _create([aid], first, end, "advertiser", True, None, [], only)}   # spend and impressions by day
        for d in dict.fromkeys(days):
            refs[f"d{d}"] = await _create([aid], (date.fromisoformat(end) - timedelta(days=d - 1)).isoformat(), end,
                                          "advertiser", False, None, [], only, kind="REACH", base=REACH_METRICS)
    got: dict[str, list[dict[str, Any]]] = {}
    stop = asyncio.get_running_loop().time() + min(current().left() - 10, max(0.0, float(wait_s)))
    while True:
        for k, (q, r_) in refs.items():
            if k not in got:
                _state, rows = await _check(q, r_, {aid}, ("account_id", "spend") if k == "std" else REACH_NEED)
                if rows is not None:
                    got[k] = rows
        if len(got) == len(refs) or asyncio.get_running_loop().time() + POLL_S > stop:
            break
        await asyncio.sleep(POLL_S)
    if len(got) < len(refs):
        ref = ";".join(f"{k}={q}:{r_}" for k, (q, r_) in refs.items()) + f";end={end}"
        return {"status": "running", "report_ref": ref, "ready": len(got), "of": len(refs),
                "note": "DV360 is still building these reports. Collect them later with reach_curve(report_ref)."}
    by_day = {str(x.get("date") or "")[:10].replace("/", "-"): x for x in got.pop("std")}
    cur = next((str(x.get("currency")) for x in by_day.values() if x.get("currency")), None)
    rows: list[dict[str, Any]] = []
    for k in sorted(got, key=lambda k: int(k[1:])):
        d = int(k[1:])
        since = (date.fromisoformat(end) - timedelta(days=d - 1)).isoformat()
        win = [x for day, x in by_day.items() if since <= day <= end]
        reach = sum(int(x.get("reach") or 0) for x in got[k])
        imps = sum(int(x.get("impressions") or 0) for x in win)
        spend = round(sum(float(x.get("spend") or 0) for x in win), 2)
        rows.append({"account_id": aid, "kind": "actual", "days": d, "start_date": since, "end_date": end,
                     "impressions": imps, "spend": spend, "reach": reach,
                     "frequency": round(imps / reach, 2) if reach else None, "currency": cur})
    ceiling = _fit([(r["impressions"], r["reach"]) for r in rows])
    out: dict[str, Any] = {"status": "done", "account_id": aid, "currency": cur, "end_date": end,
                           "audience_ceiling": round(ceiling) if ceiling else None}
    last = rows[-1] if rows else None
    if ceiling and last and last["impressions"]:
        cpm = last["spend"] / last["impressions"]
        for m in PROJECT:
            imps = last["impressions"] * m
            reach = ceiling * (1 - math.exp(-imps / ceiling))
            rows.append({"account_id": aid, "kind": "projected", "days": None, "start_date": None, "end_date": None,
                         "impressions": round(imps), "spend": round(imps * cpm, 2), "reach": round(reach),
                         "frequency": round(imps / reach, 2) if reach else None, "currency": cur, "times": m})
    else:
        out["note"] = "Too little reach was measured to fit a curve: try a longer period or more windows."
    for x in rows:                                    # on every row too, so a table of the rows keeps it
        x["audience_ceiling"] = out["audience_ceiling"]
    return {**c.rows_out(rows), **out}


@c.tool(deadline_arg="deadline")
async def get_report(ctx: Context, report_ref: str, advertiser_ids: list[str], wait_s: float = 40,
                     deadline: float | None = None) -> dict[str, Any]:
    """Wait for a report started with run_report (its report_ref and the same advertiser_ids)."""
    m = _REF.match(str(report_ref or ""))
    if not m:
        raise ToolError("report_ref isn't one this connector gave out.")
    ids = {c.allow(a) for a in advertiser_ids or []}
    if not ids:
        raise ToolError("Pass the advertiser_ids the report was started for.")
    return await _wait(m.group(1), m.group(2), wait_s, ids)


# ----------------------------------------------------------------------------- live changes (approved on a card)
# venxr's levels: campaign = campaign, adset = insertion order, ad = line item.
STATUS = {"choice": ["ACTIVE", "PAUSED"]}
PACING = {"choice": ["EVEN", "AHEAD", "ASAP"]}
# How many of each period a frequency cap may span (DV360's FrequencyCap.timeUnitCount); LIFETIME is deprecated, so
# it is read but never set.
TIME_UNITS = {"MINUTES": 59, "HOURS": 23, "DAYS": 6, "WEEKS": 4, "MONTHS": 1}
FIXED_BID_MAX = 1_000_000_000            # a line item's fixed bid: at most 1,000 in the advertiser currency (micros)
# A frequency cap is three plain fields, each read back as it was sent: at most frequency_cap_impressions per
# frequency_cap_period_count frequency_cap_periods (UNLIMITED: no cap). Dates (time) are whole days; money is in micros.
CAP = {"frequency_cap_impressions": "json", "frequency_cap_period": {"choice": ["UNLIMITED", *TIME_UNITS]},
       "frequency_cap_period_count": "json"}
WRITABLE = {"campaign": {"name": "text", "status": STATUS, "planned_spend": "money", "start_date": "time",
                         "end_date": "time", **CAP},
            "adset": {"name": "text", "status": STATUS, "budget": "money", "pacing_type": PACING, "daily_max": "money",
                      **CAP},
            "ad": {"name": "text", "status": STATUS, "fixed_bid": "money", "budget": "money", "pacing_type": PACING,
                   "daily_max": "money", "start_date": "time", "end_date": "time", **CAP}}
PATH = {"campaign": "campaigns", "adset": "insertionOrders", "ad": "lineItems"}
IDKEY = {"campaign": "campaignId", "adset": "insertionOrderId", "ad": "lineItemId"}


@c.tool()
async def writable_fields(ctx: Context) -> dict[str, Any]:
    """What venxr may change per level (adset = insertion order, ad = line item). Money is in micros; an insertion
    order's budget is the budget segment running today; a line item's dates make its flight its own (CUSTOM)."""
    return {"levels": WRITABLE, "money_unit": 1_000_000}


def _amount(v: Any) -> str:
    """A money amount as DV360 holds it (micros, as text); "" when there is none."""
    return str(v) if v not in (None, "") else ""


def _freq(fc: Any) -> dict[str, Any] | None:
    """A frequency cap in plain keys: unlimited, or at most max_impressions per time_unit_count time_units."""
    if not isinstance(fc, dict):
        return None
    if fc.get("unlimited"):
        return {"unlimited": True}
    out = {"unlimited": False, "max_impressions": fc.get("maxImpressions"), "max_views": fc.get("maxViews"),
           "time_unit": _strip(fc.get("timeUnit"), "TIME_UNIT_"), "time_unit_count": fc.get("timeUnitCount")}
    return {k: v for k, v in out.items() if v not in (None, "")}


def _segments(io_: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"amount": _amount(s.get("budgetAmountMicros")), "start_date": _day((s.get("dateRange") or {}).get("startDate")),
             "end_date": _day((s.get("dateRange") or {}).get("endDate")), "description": s.get("description") or "",
             "campaign_budget_id": str(s.get("campaignBudgetId") or "") or None}
            for s in (io_.get("budget") or {}).get("budgetSegments") or []]


def _percent(micros: Any) -> float | None:
    """A DV360 percentage in micros as a percent (70000 is 7%)."""
    try:
        return round(int(micros) / 10_000, 4) if micros not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _current(segs: list[dict[str, Any]], today: date | None = None) -> dict[str, Any] | None:
    """The budget segment running today (an insertion order's budget now), if any."""
    d = (today or date.today()).isoformat()
    return next((s for s in segs if (s["start_date"] or "") <= d <= (s["end_date"] or "9999-12-31")), None)


def _bids(bs: Any) -> dict[str, Any]:
    """A bid strategy: its kind (fixedBid, maximizeSpendAutoBid, performanceGoalAutoBid, youtubeAndPartnersBid,
    demandGenBid) and its settings (amounts in micros)."""
    bs = bs if isinstance(bs, dict) else {}
    kind = next(iter(bs), "")
    d = bs.get(kind) if isinstance(bs.get(kind), dict) else {}
    return {"bid_strategy": kind,
            "fixed_bid": _amount(d.get("bidAmountMicros")) if kind == "fixedBid" else "",
            "bid_goal": _strip(d.get("performanceGoalType"), "BIDDING_STRATEGY_PERFORMANCE_GOAL_TYPE_")
            or _strip(_strip(d.get("type"), "YOUTUBE_AND_PARTNERS_BIDDING_STRATEGY_TYPE_"), "DEMAND_GEN_BIDDING_STRATEGY_TYPE_")
            or "",
            "bid_goal_amount": _amount(d.get("performanceGoalAmountMicros") or d.get("value")),
            "max_average_cpm_bid": _amount(d.get("maxAverageCpmBidAmountMicros")),
            "raise_bid_for_deals": d.get("raiseBidForDeals"),
            "custom_bidding_algorithm_id": str(d.get("customBiddingAlgorithmId") or "") or None}


def _obj(level: str, aid: str, raw: dict[str, Any]) -> dict[str, Any]:
    """An object with its settings as DV360 holds them (money in micros as text, dates YYYY-MM-DD). The keys of
    writable_fields are read from here, so a change is read back from the same place."""
    st = str(raw.get("entityStatus") or "").removeprefix("ENTITY_STATUS_")
    o: dict[str, Any] = {"id": str(raw.get(IDKEY[level])), "account_id": aid, "name": raw.get("displayName"), "status": st,
                         "update_time": raw.get("updateTime") or ""}
    if level in ("adset", "ad"):
        o["campaign_id"] = str(raw.get("campaignId") or "")
    fc = _freq(raw.get("frequencyCap"))
    o["frequency_cap"] = fc
    o["frequency_cap_impressions"] = None if not fc or fc.get("unlimited") else fc.get("max_impressions")
    o["frequency_cap_period"] = None if not fc else "UNLIMITED" if fc.get("unlimited") else fc.get("time_unit")
    o["frequency_cap_period_count"] = None if not fc or fc.get("unlimited") else fc.get("time_unit_count")
    if level == "campaign":
        g, fl = raw.get("campaignGoal") or {}, raw.get("campaignFlight") or {}
        pg = g.get("performanceGoal") or {}
        o.update(objective=_strip(g.get("campaignGoalType"), "CAMPAIGN_GOAL_TYPE_") or "",
                 performance_goal=_strip(pg.get("performanceGoalType"), "PERFORMANCE_GOAL_TYPE_") or "",
                 performance_goal_amount=_amount(pg.get("performanceGoalAmountMicros")),      # CPM, CPC, CPA, CPIAVC, VCPM
                 performance_goal_percent=_percent(pg.get("performanceGoalPercentageMicros")),  # CTR, viewability, VTR...
                 performance_goal_text=pg.get("performanceGoalString") or "",                  # OTHER
                 planned_spend=_amount(fl.get("plannedSpendAmountMicros")),
                 start_date=_day((fl.get("plannedDates") or {}).get("startDate")) or "",
                 end_date=_day((fl.get("plannedDates") or {}).get("endDate")) or "",
                 campaign_budgets=[{"id": str(b.get("budgetId") or ""), "name": b.get("displayName") or "",
                                    "amount": _amount(b.get("budgetAmountMicros")),
                                    "unit": _strip(b.get("budgetUnit"), "BUDGET_UNIT_"),
                                    "external_source": _strip(b.get("externalBudgetSource"), "EXTERNAL_BUDGET_SOURCE_"),
                                    "start_date": _day((b.get("dateRange") or {}).get("startDate")),
                                    "end_date": _day((b.get("dateRange") or {}).get("endDate"))}
                                   for b in raw.get("campaignBudgets") or []])
        return o
    p = raw.get("pacing") or {}
    o.update(pacing_period=_strip(p.get("pacingPeriod"), "PACING_PERIOD_") or "",
             pacing_type=_strip(p.get("pacingType"), "PACING_TYPE_") or "",
             daily_max=_amount(p.get("dailyMaxMicros")), daily_max_impressions=p.get("dailyMaxImpressions"),
             **_bids(raw.get("bidStrategy")))
    if level == "adset":
        segs = _segments(raw)
        now_seg = _current(segs)
        kpi = raw.get("kpi") or {}
        o.update(insertion_order_type=_strip(raw.get("insertionOrderType"), "INSERTION_ORDER_TYPE_") or "",
                 budget_unit=_strip((raw.get("budget") or {}).get("budgetUnit"), "BUDGET_UNIT_") or "",
                 budget_automation=_strip((raw.get("budget") or {}).get("automationType"),
                                          "INSERTION_ORDER_AUTOMATION_TYPE_") or "",
                 budget_segments=segs, budget=now_seg["amount"] if now_seg else "",
                 start_date=min((s["start_date"] for s in segs if s["start_date"]), default=""),
                 end_date=max((s["end_date"] for s in segs if s["end_date"]), default=""),
                 kpi_type=_strip(kpi.get("kpiType"), "KPI_TYPE_") or "",
                 kpi_amount=_amount(kpi.get("kpiAmountMicros")),             # CPM, CPC, CPA, CPIAVC, VCPM (micros)
                 kpi_percent=_percent(kpi.get("kpiPercentageMicros")),       # CTR, viewability, VTR, completion rates
                 kpi_text=kpi.get("kpiString") or "",                        # OTHER
                 optimization_objective=str(raw.get("optimizationObjective") or "").removeprefix("OPTIMIZATION_OBJECTIVE_"),
                 reservation_type=_strip(raw.get("reservationType"), "RESERVATION_TYPE_") or "",
                 integration_code=(raw.get("integrationDetails") or {}).get("integrationCode") or "",
                 partner_costs=len(raw.get("partnerCosts") or []))
        return o
    b, fl = raw.get("budget") or {}, raw.get("flight") or {}
    custom = fl.get("flightDateType") == "LINE_ITEM_FLIGHT_DATE_TYPE_CUSTOM"
    cc = raw.get("conversionCounting") or {}
    o.update(insertion_order_id=str(raw.get("insertionOrderId") or ""),
             line_item_type=_strip(raw.get("lineItemType"), "LINE_ITEM_TYPE_") or "",
             flight_type="CUSTOM" if custom else "INHERITED",
             start_date=(_day((fl.get("dateRange") or {}).get("startDate")) or "") if custom else "",
             end_date=(_day((fl.get("dateRange") or {}).get("endDate")) or "") if custom else "",
             budget_allocation=_strip(b.get("budgetAllocationType"), "LINE_ITEM_BUDGET_ALLOCATION_TYPE_") or "",
             budget_unit=_strip(b.get("budgetUnit"), "BUDGET_UNIT_") or "",
             budget=_amount(b.get("maxAmount")),
             creative_ids=[str(x) for x in raw.get("creativeIds") or []],
             warnings=[str(_strip(w, "LINE_ITEM_WARNING_MESSAGE_")) for w in raw.get("warningMessages") or []],
             partner_revenue_model=_strip((raw.get("partnerRevenueModel") or {}).get("markupType"),
                                          "PARTNER_REVENUE_MODEL_MARKUP_TYPE_") or "",
             partner_revenue_amount=str((raw.get("partnerRevenueModel") or {}).get("markupAmount") or ""),   # CPM: micros; % types: millis
             conversion_floodlight_ids=[str(f.get("floodlightActivityId")) for f in cc.get("floodlightActivityConfigs") or []
                                        if f.get("floodlightActivityId")],
             conversion_floodlights=[{"id": str(f.get("floodlightActivityId")),
                                      "post_click_days": f.get("postClickLookbackWindowDays"),
                                      "post_view_days": f.get("postViewLookbackWindowDays")}
                                     for f in cc.get("floodlightActivityConfigs") or [] if f.get("floodlightActivityId")],
             exclude_new_exchanges=raw.get("excludeNewExchanges"),
             optimize_fixed_bidding=raw.get("optimizeFixedBidding"),
             reservation_type=_strip(raw.get("reservationType"), "RESERVATION_TYPE_") or "",
             contains_eu_political_ads=raw.get("containsEuPoliticalAds") or "",
             integration_code=(raw.get("integrationDetails") or {}).get("integrationCode") or "",
             mobile_app_id=(raw.get("mobileApp") or {}).get("appId") or "",
             mobile_app_platform=(raw.get("mobileApp") or {}).get("platform") or "",
             targeting_expansion=raw.get("targetingExpansion") or None,
             post_view_count_percent=int(cc["postViewCountPercentageMillis"]) / 1000          # an int64 sent as text
             if cc.get("postViewCountPercentageMillis") not in (None, "") else None)
    return o


async def _read(aid: str, level: str, ids: list[str], raws: dict[str, dict[str, Any]] | None = None
                ) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, str]]]:
    """Objects by id (and their errors); `raws`, when given, gets each object as DV360 sent it."""
    objs: dict[str, dict[str, Any]] = {}
    errs: dict[str, dict[str, str]] = {}
    sem = asyncio.Semaphore(5)

    async def one(i: str) -> None:
        async with sem:
            try:
                raw = await c.json("GET", f"{DV}/v4/advertisers/{aid}/{PATH[level]}/{i}", headers=_auth())
            except ApiError as e:
                if e.status == 401:
                    raise
                errs[i] = {"message": "not found in this advertiser" if e.status == 404 else short(e)}
                return
            objs[i] = _obj(level, aid, raw)
            if raws is not None:
                raws[i] = raw
    await asyncio.gather(*(one(i) for i in ids))
    return objs, errs


def _check_ids(level: str, ids: list[Any]) -> list[str]:
    if level not in WRITABLE:
        raise ToolError("level must be campaign, adset (insertion order) or ad (line item).")
    out = list(dict.fromkeys(str(i).strip() for i in ids or []))
    if not out or len(out) > 200 or any(not _ID.match(i) for i in out):
        raise ToolError("Pass 1 to 200 numeric ids.")
    return out


@c.tool()
async def get_objects(ctx: Context, account_id: str, level: str, ids: list[str]) -> dict[str, Any]:
    """Campaigns, insertion orders (level adset) or line items (level ad) of one advertiser as they are now, with
    every setting: status, update_time, frequency_cap; campaigns: objective, performance goal, planned_spend,
    start_date / end_date, campaign_budgets; insertion orders: budget (the segment running today), budget_segments,
    budget_unit, pacing_period / pacing_type / daily_max, kpi_type / kpi_value, bid strategy; line items:
    line_item_type, insertion_order_id, flight_type (CUSTOM or INHERITED from its insertion order) and dates,
    budget / budget_allocation / budget_unit, pacing, bid_strategy / fixed_bid / bid_goal, creative_ids, warnings,
    partner_revenue_model and conversion counting. Money is in micros (as text), dates YYYY-MM-DD."""
    aid = c.allow(account_id)
    objs, errs = await _read(aid, level, _check_ids(level, ids))
    return {"objects": list(objs.values()), "errors": errs}


PARENT_KEY = {"adset": "campaignId", "ad": "insertionOrderId"}     # the field holding an object's parent id
_WORD = re.compile(r"^[A-Z_]{1,40}$")


def _list_filter(level: str, parent_id: str | None, statuses: list[str] | None) -> str:
    if level not in PATH:
        raise ToolError("level must be campaign, adset (insertion order) or ad (line item).")
    words = [str(v).upper().removeprefix("ENTITY_STATUS_") for v in statuses or []]
    if any(not _WORD.match(w) for w in words):
        raise ToolError("statuses are words such as ACTIVE or PAUSED.")
    parts = [_status_head([f"ENTITY_STATUS_{w}" for w in words]).removesuffix(" AND ")] if words else []
    if parent_id:
        if level == "campaign" or not _ID.match(str(parent_id)):
            raise ToolError("parent_id is a campaign id (level adset) or an insertion order id (level ad).")
        parts.append(f'{PARENT_KEY[level]}="{parent_id}"')
    return " AND ".join(parts)


def _item(level: str, o: dict[str, Any]) -> dict[str, Any]:
    return {"id": str(o.get(IDKEY[level])), "name": o.get("displayName") or "",
            "status": str(o.get("entityStatus") or "").removeprefix("ENTITY_STATUS_"),
            "parent_id": str(o.get(PARENT_KEY[level]) or "") or None if level in PARENT_KEY else None,
            "update_time": o.get("updateTime") or ""}


def _matches(level: str, o: dict[str, Any], search: str) -> bool:
    """A name search: every word of it in the name or the object's own id, letter case ignored."""
    hay = f"{o.get('displayName') or ''} {o.get(IDKEY[level]) or ''}".lower()
    return all(w in hay for w in search.lower().split())


SEARCH_PAGES = 50           # pages one search call reads (200 objects each) before it hands back a cursor


@c.tool()
async def list_objects(ctx: Context, account_id: str, level: str, parent_id: str | None = None,
                       statuses: list[str] | None = None, search: str | None = None, after: str | None = None,
                       limit: int = 200) -> dict[str, Any]:
    """One level of an advertiser, one page at a time: campaigns, insertion orders (level adset; parent_id: a
    campaign) or line items (level ad; parent_id: an insertion order). Each item: id, name, status (ACTIVE, PAUSED,
    ARCHIVED, DRAFT, ...), parent_id and update_time. statuses keeps only those statuses; search keeps the ones whose
    name (or id) has every word of it, letter case ignored. Pass next_after back as after."""
    aid = c.allow(account_id)
    flt = _list_filter(level, parent_id, statuses)
    want = max(1, min(int(limit), 200))
    q = str(search or "").strip()
    items: list[dict[str, Any]] = []
    tok = after
    for _ in range(SEARCH_PAGES if q else 1):        # a search reads on until it has a page of matches (DV360 can't search names)
        page = await c.json("GET", f"{DV}/v4/advertisers/{aid}/{PATH[level]}", headers=_auth(),
                            params={k: v for k, v in {"pageSize": min(200 if q else want, PAGE_MAX[PATH[level]]), "filter": flt,
                                                      "pageToken": tok}.items() if v not in (None, "")})
        items += [_item(level, o) for o in page.get(PATH[level]) or [] if not q or _matches(level, o, q)]
        tok = page.get("nextPageToken") or None
        if not tok or len(items) >= want or current().left() < 10:
            break
    return {"account_id": aid, "level": level, "items": items, "next_after": tok}


@c.tool()
async def count_objects(ctx: Context, account_id: str, level: str, parent_id: str | None = None,
                        search: str | None = None) -> dict[str, Any]:
    """How many campaigns, insertion orders (level adset) or line items (level ad) an advertiser has, by status
    (ACTIVE, PAUSED, DRAFT, ARCHIVED): counts = {status: n}. parent_id and search as in list_objects."""
    aid = c.allow(account_id)
    # every status: a list with no entityStatus filter leaves archived ones out
    flt = _list_filter(level, parent_id, ["ACTIVE", "PAUSED", "DRAFT", "ARCHIVED"])
    q = str(search or "").strip()
    rows = await _list(f"advertisers/{aid}/{PATH[level]}", PATH[level], {"pageSize": 200, "filter": flt})
    counts: dict[str, int] = {}
    for o in rows:
        if not q or _matches(level, o, q):
            st = str(o.get("entityStatus") or "").removeprefix("ENTITY_STATUS_") or "UNKNOWN"
            counts[st] = counts.get(st, 0) + 1
    return {"account_id": aid, "level": level, "counts": counts, "total": sum(counts.values())}


def _option(o: dict[str, Any]) -> dict[str, Any]:
    """One assigned targeting option in plain keys, whatever its type: its value (the name DV360 shows, else its
    first setting), whether it excludes, and its own details as DV360 gives them."""
    kind = str(o.get("targetingType") or "").removeprefix("TARGETING_TYPE_")
    det = next((v for k, v in o.items() if k.endswith("Details") and isinstance(v, dict)), {}) or {}
    value = det.get("displayName") or next((v for k, v in det.items() if isinstance(v, str)
                                            and k not in ("targetingOptionId",) and not k.endswith("Id")), None) \
        or next((str(v) for k, v in det.items() if k.endswith("Id") and v), None)
    return {"type": kind, "value": value, "excluded": bool(det.get("negative")) or kind.endswith("_EXCLUSION"),
            "inherited": _strip(o.get("inheritance"), "INHERITANCE_") or None, "details": det}


@c.tool(deadline_arg="deadline")
async def get_targeting(ctx: Context, account_id: str, line_item_ids: list[str], types: list[str] | None = None,
                        deadline: float | None = None) -> dict[str, Any]:
    """Everything each line item targets or excludes, every type: places (GEO_REGION, POI, lists), LANGUAGE,
    AGE_RANGE, GENDER, PARENTAL_STATUS, HOUSEHOLD_INCOME, DEVICE_TYPE, OPERATING_SYSTEM, BROWSER, ENVIRONMENT,
    AUDIENCE_GROUP, brand safety (DIGITAL_CONTENT_LABEL_EXCLUSION, SENSITIVE_CATEGORY_EXCLUSION,
    THIRD_PARTY_VERIFIER), VIEWABILITY, EXCHANGE, INVENTORY_SOURCE, SUB_EXCHANGE, URL, APP, CHANNEL, KEYWORD,
    NEGATIVE_KEYWORD_LIST, ON_SCREEN_POSITION, video positions and sizes, DAY_AND_TIME and more. types: only these
    (TARGETING_TYPE_ prefix optional). Answer: targeting = {line item id: {type: [{value, excluded, inherited,
    details}]}}; a line item with nothing of a type has no key for it (it isn't limited by that type)."""
    aid = c.allow(account_id)
    ids = _nums(line_item_ids, "line item")
    if not ids or len(ids) > 500:
        raise ToolError("Pass 1 to 500 line item ids.")
    kinds = [str(t).upper().removeprefix("TARGETING_TYPE_") for t in types or []]
    if any(not _WORD.match(k) for k in kinds):
        raise ToolError("types are words such as GEO_REGION or BROWSER.")
    flt = " OR ".join(f'targetingType="TARGETING_TYPE_{k}"' for k in kinds)
    sem = asyncio.Semaphore(TARGETING_PARALLEL)

    async def chunk(part: list[str]) -> list[dict[str, Any]]:
        async with sem:
            return await _list(f"advertisers/{aid}/lineItems:bulkListAssignedTargetingOptions",
                               "lineItemAssignedTargetingOptions",
                               {"lineItemIds": part, "pageSize": 5000, **({"filter": flt} if flt else {})})
    uniq = list(dict.fromkeys(ids))
    got = await asyncio.gather(*(chunk(uniq[i:i + TARGETING_CHUNK]) for i in range(0, len(uniq), TARGETING_CHUNK)))
    out: dict[str, dict[str, list[dict[str, Any]]]] = {i: {} for i in uniq}
    for rows in got:
        for r in rows:
            o = _option(r.get("assignedTargetingOption") or {})
            out.setdefault(str(r.get("lineItemId")), {}).setdefault(o["type"], []).append(o)
    return {"account_id": aid, "targeting": out}


@c.tool()
async def get_advertiser(ctx: Context, account_id: str) -> dict[str, Any]:
    """One advertiser's own settings: name, partner, status, currency, time zone, website (domain), ad server
    (DV360 only, a third party, or Campaign Manager 360 linked with its account, floodlight configuration and data
    and cost sharing), whether it serves EU political ads, creative settings (IAS client, OBA compliance, dynamic
    creatives), whether TV is exempt from viewability targeting, Prisma, its billing profile and integration code."""
    aid = c.allow(account_id)
    a = await c.json("GET", f"{DV}/v4/advertisers/{aid}", headers=_auth())
    g, srv, cr = a.get("generalConfig") or {}, a.get("adServerConfig") or {}, a.get("creativeConfig") or {}
    cm = srv.get("cmHybridConfig") or {}
    return {"account_id": aid, "name": a.get("displayName"), "partner_id": str(a.get("partnerId") or ""),
            "status": str(a.get("entityStatus") or "").removeprefix("ENTITY_STATUS_"),
            "currency": g.get("currencyCode"), "timezone": g.get("timeZone"), "domain": g.get("domainUrl"),
            "ad_server": "CAMPAIGN_MANAGER_360" if cm else "THIRD_PARTY" if "thirdPartyOnlyConfig" in srv else
            "DV360" if srv else None,
            "cm_account_id": str(cm.get("cmAccountId") or "") or None,
            "cm_floodlight_config_id": str(cm.get("cmFloodlightConfigId") or "") or None,
            "cm_advertiser_ids": [str(x) for x in cm.get("cmAdvertiserIds") or []],
            "dv360_to_cm_data_sharing": cm.get("dv360ToCmDataSharingEnabled"),
            "dv360_to_cm_cost_reporting": cm.get("dv360ToCmCostReportingEnabled"),
            "contains_eu_political_ads": a.get("containsEuPoliticalAds") or None,
            "ias_client_id": cr.get("iasClientId") or None, "oba_compliance_disabled": cr.get("obaComplianceDisabled"),
            "dynamic_creative_enabled": cr.get("dynamicCreativeEnabled"),
            "tv_exempt_from_viewability": (a.get("servingConfig") or {}).get("exemptTvFromViewabilityTargeting"),
            "prisma_enabled": a.get("prismaEnabled"),
            "billing_profile_id": str((a.get("billingConfig") or {}).get("billingProfileId") or "") or None,
            "integration_code": (a.get("integrationDetails") or {}).get("integrationCode"),
            "update_time": a.get("updateTime") or ""}


def _audience(x: dict[str, Any]) -> dict[str, Any]:
    return {"id": str(x.get("firstPartyAndPartnerAudienceId") or ""), "name": x.get("displayName"),
            "description": x.get("description") or None,
            "type": str(x.get("firstPartyAndPartnerAudienceType") or "").removeprefix("TYPE_") or None,
            "audience_type": x.get("audienceType") or None, "source": x.get("audienceSource") or None,
            "membership_days": x.get("membershipDurationDays"),
            **{re.sub(r"(?<!^)(?=[A-Z])", "_", k).lower(): v for k, v in x.items() if k.endswith("AudienceSize")}}


AUDIENCE_SIZES_MAX = 100        # audiences read one by one for their sizes in one call


@c.tool()
async def list_audiences(ctx: Context, account_id: str, ids: list[str] | None = None) -> dict[str, Any]:
    """The first-party and partner audiences an advertiser can use (the ids line items target in AUDIENCE_GROUP):
    id, name, type (FIRST_PARTY or PARTNER), audience_type, source, membership_days. With ids (up to 100), each is
    read on its own and also has its sizes (display, active display, YouTube, Gmail, mobile app, mobile web,
    desktop; DV360 gives sizes under 1,000 as 0). Without ids, every audience is listed, without sizes (DV360's list
    leaves them out)."""
    aid = c.allow(account_id)
    want = list(dict.fromkeys(_nums(ids, "audience")))
    if len(want) > AUDIENCE_SIZES_MAX:
        raise ToolError(f"Pass up to {AUDIENCE_SIZES_MAX} audience ids (or none to list them all, without sizes).")
    if not want:
        rows = await _list("firstPartyAndPartnerAudiences", "firstPartyAndPartnerAudiences", {"advertiserId": aid, "pageSize": 5000})
        return {"account_id": aid, "audiences": [_audience(x) for x in rows], "missing": [],
                "note": "Sizes aren't in DV360's list: pass ids to read them."}
    out: dict[str, dict[str, Any]] = {}
    sem = asyncio.Semaphore(5)

    async def one(i: str) -> None:
        async with sem:
            try:
                out[i] = _audience(await c.json("GET", f"{DV}/v4/firstPartyAndPartnerAudiences/{i}", headers=_auth(),
                                                params={"advertiserId": aid}))
            except ApiError as e:
                if e.status == 401:
                    raise
    await asyncio.gather(*(one(i) for i in want))
    return {"account_id": aid, "audiences": [out[i] for i in want if i in out], "missing": [i for i in want if i not in out]}


@c.tool()
async def get_budgets(ctx: Context, account_id: str) -> dict[str, Any]:
    """Every active insertion order's budget now, for budget alerts (Default Governance): its daily maximum (with
    daily pacing) and the budget segment running today with its end date, in micros. Line item budgets sit inside
    their insertion order's, so they are not listed again. An insertion order budgeted in impressions has no money
    budget (unit IMPRESSIONS, amounts left out)."""
    aid = c.allow(account_id)
    rows = await _list(f"advertisers/{aid}/insertionOrders", "insertionOrders",
                       {"pageSize": 200, "filter": 'entityStatus="ENTITY_STATUS_ACTIVE"'})
    out = []
    for raw in rows:
        o = _obj("adset", aid, raw)
        if o["status"] != "ACTIVE":
            continue
        seg = _current(o["budget_segments"])
        money = o["budget_unit"] == "CURRENCY"
        out.append({"level": "adset", "id": o["id"], "parent_id": o["campaign_id"], "status": "active",
                    "unit": o["budget_unit"] or None,
                    "daily": (o["daily_max"] or None) if money and o["pacing_period"] == "DAILY" else None,
                    "lifetime": (seg["amount"] or None) if money and seg else None,
                    "end_date": (seg["end_date"] if seg else None) or o["end_date"] or None})
    return {"account_id": aid, "money_unit": 1_000_000, "budgets": out, "truncated": False}


def _creative(cr: dict[str, Any]) -> dict[str, Any]:
    rv, dim = cr.get("reviewStatus") or {}, cr.get("dimensions") or {}
    size = lambda d: f"{d['widthPixels']}x{d['heightPixels']}" if d.get("widthPixels") and d.get("heightPixels") else None
    return {"id": str(cr.get("creativeId") or ""), "name": cr.get("displayName"),
            "status": str(cr.get("entityStatus") or "").removeprefix("ENTITY_STATUS_"),
            "creative_type": _strip(cr.get("creativeType"), "CREATIVE_TYPE_"),
            "hosting_source": _strip(cr.get("hostingSource"), "HOSTING_SOURCE_"), "dynamic": cr.get("dynamic"),
            "dimensions": size(dim), "additional_dimensions": [x for x in map(size, cr.get("additionalDimensions") or []) if x],
            "media_duration": cr.get("mediaDuration") or None,
            "approval_status": _strip(rv.get("approvalStatus"), "APPROVAL_STATUS_"),
            "creative_and_landing_page_review": _strip(rv.get("creativeAndLandingPageReviewStatus"), "REVIEW_STATUS_"),
            "content_and_policy_review": _strip(rv.get("contentAndPolicyReviewStatus"), "REVIEW_STATUS_"),
            "exchange_reviews": {str(_strip(x.get("exchange"), "EXCHANGE_")): _strip(x.get("status"), "REVIEW_STATUS_")
                                 for x in rv.get("exchangeReviewStatuses") or []},
            "exit_urls": [{"type": _strip(e.get("type"), "EXIT_EVENT_TYPE_"), "url": e.get("url"), "name": e.get("name")}
                          for e in cr.get("exitEvents") or []],
            "assets": {str(_strip(a.get("role"), "ASSET_ROLE_")): (a.get("asset") or {}).get("content")
                       or (a.get("asset") or {}).get("mediaId") for a in cr.get("assets") or []},
            "tracker_urls": [str(u) for u in cr.get("trackerUrls") or []], "js_tracker_url": cr.get("jsTrackerUrl") or None,
            "third_party_urls": [{"type": _strip(u.get("type"), "THIRD_PARTY_URL_TYPE_"), "url": u.get("url")}
                                 for u in cr.get("thirdPartyUrls") or []],
            "vast_tag_url": cr.get("vastTagUrl") or None, "third_party_tag": bool(cr.get("thirdPartyTag")),
            "skippable": cr.get("skippable"), "universal_ad_id": (cr.get("universalAdId") or {}).get("id"),
            "ias_campaign_monitoring": cr.get("iasCampaignMonitoring"), "require_html5": cr.get("requireHtml5"),
            "require_mraid": cr.get("requireMraid"), "oba_icon": (cr.get("obaIcon") or {}).get("program"),
            "cm_placement_id": str((cr.get("cmTrackingAd") or {}).get("cmPlacementId") or cr.get("cmPlacementId") or "") or None,
            "line_item_ids": [str(x) for x in cr.get("lineItemIds") or []], "integration_code": cr.get("integrationCode") or None,
            "create_time": cr.get("createTime") or "", "update_time": cr.get("updateTime") or ""}


@c.tool(deadline_arg="deadline")
async def get_creatives(ctx: Context, account_id: str, ids: list[str] | None = None, line_item_ids: list[str] | None = None,
                        statuses: list[str] | None = None, deadline: float | None = None) -> dict[str, Any]:
    """Creatives with every setting: type, hosting source, size and extra sizes, video duration, review (approval,
    creative and landing page, content and policy, each exchange), exit (landing page) URLs, assets by role
    (headline, body, call to action, images...), tracker, third-party and VAST URLs, skippable, universal ad id, IAS
    monitoring, OBA icon, the Campaign Manager placement and the line items it is assigned to. ids: these
    creatives; line_item_ids: the creatives of these line items; statuses: ACTIVE, PAUSED, ARCHIVED (archived ones
    are left out unless asked). One of ids or line_item_ids is needed."""
    aid = c.allow(account_id)
    crs, lis = _nums(ids, "creative"), _nums(line_item_ids, "line item")
    if not (crs or lis):
        raise ToolError("Pass ids (creatives) or line_item_ids (their line items' creatives).")
    words = [str(v).upper().removeprefix("ENTITY_STATUS_") for v in statuses or []]
    if any(w not in ("ACTIVE", "PAUSED", "ARCHIVED") for w in words):
        raise ToolError("statuses are ACTIVE, PAUSED or ARCHIVED.")
    # DV360 takes one entityStatus restriction per creatives filter: one list per status asked
    heads = [f'entityStatus="ENTITY_STATUS_{w}" AND ' for w in dict.fromkeys(words)] or [""]
    got: dict[str, dict[str, Any]] = {}
    for head in heads:
        rows = await _list_by(f"advertisers/{aid}/creatives", "creatives", "creativeId", crs, head) if crs else []
        if lis:
            rows += [x for f in _by_ids("lineItemIds", lis, head, op=":")
                     for x in await _list(f"advertisers/{aid}/creatives", "creatives", {"pageSize": 200, "filter": f})]
        for x in rows:
            got[str(x.get("creativeId"))] = x
    keep = [x for x in got.values() if (not crs or str(x.get("creativeId")) in crs)
            and (not lis or set(map(str, x.get("lineItemIds") or [])) & set(lis))]
    return {"account_id": aid, "creatives": [_creative(x) for x in keep],
            "missing": [i for i in crs if i not in {str(x.get("creativeId")) for x in keep}]}


# What DV360 is for venxr (kit/describe.py): its levels, money unit and how list_objects lists them.
D.register(c, D.describe_answer(
    label="Display & Video 360", color="#34a853", money="micros",
    paging={"cursor_out": "next_after", "cursor_in": "after"},
    levels=[{"key": "campaign", "label": "Campaign", "parent": None},
            {"key": "adset", "label": "Insertion order", "parent": "campaign", "parent_field": "parent_id"},
            {"key": "ad", "label": "Line item", "parent": "adset", "parent_field": "parent_id"}],
    list_tool="list_objects",
    inputs={"account": "account_id", "level": "level", "parent": "parent_id", "statuses": "statuses",
            "search": "search", "cursor": "after", "limit": "limit"},
    items="items", status="status", active=["ACTIVE"], count_tool="count_objects"))


def _micros_in(v: Any, what: str) -> str:
    n = int(str(v).strip())
    if n <= 0:
        raise ToolError(f"{what} must be more than 0")
    return str(n)


def _ymd_in(v: Any, what: str) -> dict[str, int]:
    try:
        return _ymd(str(v).strip()[:10])
    except ValueError:
        raise ToolError(f"{what} must be a date (YYYY-MM-DD)") from None


def _whole(v: Any, what: str) -> int:
    try:
        n = int(str(v).strip())
    except (TypeError, ValueError):
        raise ToolError(f"{what} is a whole number") from None
    if n < 1:
        raise ToolError(f"{what} must be at least 1")
    return n


def _freq_in(o: dict[str, Any], p: dict[str, Any]) -> dict[str, Any]:
    """The frequency cap DV360 takes: the object's own cap with the asked fields changed."""
    period = str(p.get("frequency_cap_period") or o.get("frequency_cap_period") or "").upper().removeprefix("TIME_UNIT_")
    if period == "UNLIMITED":
        return {"unlimited": True}
    if period not in TIME_UNITS:
        raise ToolError(f"frequency_cap_period is one of UNLIMITED, {', '.join(TIME_UNITS)}")
    most = p.get("frequency_cap_impressions", o.get("frequency_cap_impressions"))
    if most is None:
        raise ToolError("set frequency_cap_impressions too: this has no cap now")
    count = _whole(p.get("frequency_cap_period_count", o.get("frequency_cap_period_count")) or 1, "frequency_cap_period_count")
    if count > TIME_UNITS[period]:
        raise ToolError(f"a frequency cap spans at most {TIME_UNITS[period]} {period.lower()} "
                        "(DV360's limit; use a longer period instead)")
    return {"unlimited": False, "timeUnit": f"TIME_UNIT_{period}", "timeUnitCount": count,
            "maxImpressions": _whole(most, "frequency_cap_impressions")}


def _change(level: str, o: dict[str, Any], raw: dict[str, Any], params: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """The PATCH body and update mask for one object, or ToolError (in words) for a change DV360 would refuse or
    that would do something else than asked."""
    body: dict[str, Any] = {}
    mask: list[str] = []
    p = {k: v for k, v in params.items() if v is not None}
    if level == "ad" and str(o.get("line_item_type") or "").startswith("YOUTUBE_AND_PARTNERS"):
        raise ToolError("YouTube & Partners line items can't be changed through DV360's API; change it in DV360")
    if "name" in p:
        body["displayName"] = str(p["name"])
        mask.append("displayName")
    if "status" in p:
        body["entityStatus"] = "ENTITY_STATUS_" + str(p["status"]).upper()
        mask.append("entityStatus")
    if "fixed_bid" in p:
        if o.get("bid_strategy") != "fixedBid":
            raise ToolError("this line item doesn't bid a fixed amount; change its bid strategy in DV360")
        bid = _micros_in(p["fixed_bid"], "fixed_bid")
        if int(bid) > FIXED_BID_MAX:
            raise ToolError("a fixed bid is at most 1,000 in the advertiser's currency")
        body["bidStrategy"] = {"fixedBid": {"bidAmountMicros": bid}}
        mask.append("bidStrategy.fixedBid.bidAmountMicros")
    if any(k in p for k in CAP):
        body["frequencyCap"] = _freq_in(o, p)
        mask.append("frequencyCap")
    if "pacing_type" in p:
        kind = str(p["pacing_type"]).upper()
        if kind not in PACING["choice"]:
            raise ToolError(f"pacing_type is one of {', '.join(PACING['choice'])}")
        if kind == "AHEAD" and o.get("pacing_period") != "FLIGHT":       # DV360: AHEAD only over the flight, ASAP never over it
            raise ToolError("AHEAD pacing is only for pacing over the whole flight; this one paces daily")
        if kind == "ASAP" and o.get("pacing_period") == "FLIGHT":
            raise ToolError("ASAP pacing can't be used when pacing over the whole flight")
        body.setdefault("pacing", {})["pacingType"] = "PACING_TYPE_" + kind
        mask.append("pacing.pacingType")
    if "daily_max" in p:
        if o.get("pacing_period") != "DAILY":
            raise ToolError("its pacing is for the whole flight, not daily, so it has no daily maximum to change")
        body.setdefault("pacing", {})["dailyMaxMicros"] = _micros_in(p["daily_max"], "daily_max")
        mask.append("pacing.dailyMaxMicros")
    if level == "campaign":
        if "planned_spend" in p:
            body.setdefault("campaignFlight", {})["plannedSpendAmountMicros"] = _micros_in(p["planned_spend"], "planned_spend")
            mask.append("campaignFlight.plannedSpendAmountMicros")
        if "start_date" in p or "end_date" in p:
            dates = dict((raw.get("campaignFlight") or {}).get("plannedDates") or {})
            if "start_date" in p:
                today = date.today().isoformat()
                dates["startDate"] = _ymd_in(p["start_date"], "start_date")
                if (o.get("start_date") or "9999") < today:
                    raise ToolError("this campaign has already started, so its planned start date can't change; its end date can")
                if str(p["start_date"])[:10] < today:
                    raise ToolError("a new start date must be today or later")
            if "end_date" in p:
                dates["endDate"] = _ymd_in(p["end_date"], "end_date")
            if not dates.get("startDate"):
                raise ToolError("a campaign's planned dates need a start date")
            if dates.get("endDate") and _day(dates["endDate"]) < _day(dates["startDate"]):
                raise ToolError("the end date is before the start date")
            body.setdefault("campaignFlight", {})["plannedDates"] = dates
            mask.append("campaignFlight.plannedDates")
    if level == "adset" and "budget" in p:
        if o.get("budget_unit") != "CURRENCY":
            raise ToolError("this insertion order's budget is in impressions, not money; change it in DV360")
        segs = [dict(x) for x in (raw.get("budget") or {}).get("budgetSegments") or []]
        today = date.today().isoformat()
        now_i = next((i for i, x in enumerate(segs) if (_day((x.get("dateRange") or {}).get("startDate")) or "") <= today
                      <= (_day((x.get("dateRange") or {}).get("endDate")) or "9999-12-31")), None)
        if now_i is None:
            raise ToolError("no budget segment of this insertion order runs today; change its segments in DV360")
        segs[now_i]["budgetAmountMicros"] = _micros_in(p["budget"], "budget")
        body["budget"] = {"budgetSegments": segs}
        mask.append("budget.budgetSegments")
    if level == "ad":
        if "budget" in p:
            if o.get("budget_unit") != "CURRENCY" or o.get("budget_allocation") != "FIXED":
                raise ToolError("this line item has no fixed money budget of its own (it is "
                                f"{(o.get('budget_allocation') or 'unset').lower()}, in {(o.get('budget_unit') or 'unset').lower()}); "
                                "change it in DV360")
            body.setdefault("budget", {})["maxAmount"] = _micros_in(p["budget"], "budget")
            mask.append("budget.maxAmount")
        if "start_date" in p or "end_date" in p:
            dr = dict((raw.get("flight") or {}).get("dateRange") or {}) if o.get("flight_type") == "CUSTOM" else {}
            today = date.today().isoformat()
            if "start_date" in p:
                _ymd_in(p["start_date"], "start_date")
                if o.get("flight_type") == "CUSTOM" and (o.get("start_date") or "9999") < today:
                    raise ToolError("this line item has already started, so its start date can't change (DV360's rule); "
                                    "its end date can")
                if str(p["start_date"])[:10] < today:
                    raise ToolError("a new start date must be today or later")
                dr["startDate"] = _ymd_in(p["start_date"], "start_date")
            if "end_date" in p:
                dr["endDate"] = _ymd_in(p["end_date"], "end_date")
            if not (dr.get("startDate") and dr.get("endDate")):
                raise ToolError("this line item runs on its insertion order's dates: set both start_date and end_date "
                                "to give it its own")
            if _day(dr["endDate"]) < _day(dr["startDate"]):
                raise ToolError("the end date is before the start date")
            body["flight"] = {"flightDateType": "LINE_ITEM_FLIGHT_DATE_TYPE_CUSTOM", "dateRange": dr}
            mask.append("flight")
    return body, mask


@c.write_tool()
async def update_objects(ctx: Context, account_id: str, level: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    """Change campaigns, insertion orders or line items: items = [{id, params: {field: value}}] with fields from
    writable_fields (money in micros; a line item's fixed_bid only when it bids a fixed amount; daily_max only with
    daily pacing; an insertion order's budget is today's budget segment)."""
    aid = c.allow(account_id)
    items = list(items or [])[:50]
    raws: dict[str, dict[str, Any]] = {}
    now, _ = await _read(aid, level, _check_ids(level, [i.get("id") for i in items]), raws)
    results: list[dict[str, Any]] = []
    for it in items:
        oid, params = str(it.get("id")), dict(it.get("params") or {})
        bad = sorted(set(params) - set(WRITABLE[level]))
        o = now.get(oid)
        if bad or not o:
            results.append({"id": oid, "ok": False,
                            "error": f"can't change {', '.join(bad)}" if bad else "not found in this advertiser"})
            continue
        try:
            body, mask = _change(level, o, raws.get(oid) or {}, params)
            if not mask:
                raise ToolError("nothing to change")
            await c.json("PATCH", f"{DV}/v4/advertisers/{aid}/{PATH[level]}/{oid}", headers=_auth(),
                         params={"updateMask": ",".join(mask)}, json=body, retries=1)
            results.append({"id": oid, "ok": True})
        except (ApiError, ToolError, ValueError) as e:
            results.append({"id": oid, "ok": False, "error": short(e)})
    return {"account_id": aid, "level": level, "results": results}


# ----------------------------------------------------------------------------- setup (QC)
# Setup levels (kit/setup.py): campaign = campaign, adset = line item (its insertion order goes in extra), ad = one
# creative assigned to one line item (LineItem.creativeIds; id "<line item>~<creative>"). The creatives come from one
# advertiser-wide creatives.list, which is cheaper than a call per line item.
# The statuses a list is filtered by. DV360 refuses ENTITY_STATUS_SCHEDULED_FOR_DELETION in a list filter ("not valid
# for filter field entityStatus"): an object about to be deleted is never asked for, and reads as REMOVED (DV_MAP) when
# a list without a status filter returns it.
DV_STATUS = {"ACTIVE": ["ENTITY_STATUS_ACTIVE"], "PAUSED": ["ENTITY_STATUS_PAUSED"], "DRAFT": ["ENTITY_STATUS_DRAFT"],
             "REMOVED": ["ENTITY_STATUS_ARCHIVED"]}
DV_MAP = {"ENTITY_STATUS_SCHEDULED_FOR_DELETION": "REMOVED"}
DV_REVIEW = {"APPROVAL_STATUS_APPROVED_SERVABLE": "APPROVED", "APPROVAL_STATUS_PENDING_SERVABLE": "PENDING",
             "APPROVAL_STATUS_PENDING_NOT_SERVABLE": "PENDING", "APPROVAL_STATUS_REJECTED_NOT_SERVABLE": "REJECTED"}
DV_BIDS = {"fixedBid": "FIXED_BID", "maximizeSpendAutoBid": "MAXIMIZE_SPEND", "performanceGoalAutoBid": "PERFORMANCE_GOAL",
           "youtubeAndPartnersBid": "YOUTUBE_AND_PARTNERS"}
DV_TARGETING = ("GEO_REGION", "LANGUAGE", "AGE_RANGE", "GENDER", "DEVICE_TYPE", "AUDIENCE_GROUP", "REGIONAL_LOCATION_LIST",
                "POI", "PROXIMITY_LOCATION_LIST", "BUSINESS_CHAIN")
GEO_BY_LIST = frozenset({"REGIONAL_LOCATION_LIST", "POI", "PROXIMITY_LOCATION_LIST", "BUSINESS_CHAIN"})   # places set through a list or a point: not named here
SETUP_LABELS = {"campaign": "Campaign", "adset": "Line item", "ad": "Creative"}


def _strip(v: Any, prefix: str) -> str | None:
    return str(v).removeprefix(prefix) if v not in (None, "") else None


def _micros(v: Any) -> float | None:
    try:
        return round(int(v) / 1_000_000, 2) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _day(d: Any) -> str | None:
    try:
        return date(int(d["year"]), int(d["month"]), int(d["day"])).isoformat()
    except (TypeError, KeyError, ValueError):
        return None


def _cap(fc: Any) -> bool | None:
    return None if not isinstance(fc, dict) else not fc.get("unlimited")


def _nums(vals: list[str] | None, what: str) -> list[str]:
    out = [str(v).strip() for v in vals or []]
    for v in out:
        if not _ID.match(v):
            raise ToolError(f"'{v}' isn't a valid {what} id.")
    return out


def _filter(statuses: list[str], **ids: list[str]) -> str:
    """A list filter (500 characters at most): the statuses, plus each id list while it still fits (ids are also
    checked on the answer)."""
    parts = ["(" + " OR ".join(f'entityStatus="{s}"' for s in statuses) + ")"] if statuses else []
    for f, vals in ids.items():
        p = "(" + " OR ".join(f'{f}="{v}"' for v in vals) + ")"
        if vals and len(" AND ".join(parts + [p])) <= 500:
            parts.append(p)
    return " AND ".join(parts)


def _by_ids(field: str, ids: list[str], head: str = "", op: str = "=") -> list[str]:
    """Filters that name every id, each within DV360's 500-character limit (head: a condition every filter starts with). A list asked without
    its ids pages through everything the advertiser ever had, archived ones too: a large advertiser then runs out of time."""
    def one(x: str) -> str:              # op ":" is DV360's HAS, for a list field (a creative's lineItemIds:123)
        return f"{field}:{x}" if op == ":" else f'{field}="{x}"'
    out: list[list[str]] = []
    for i in ids:
        if out and len(head) + len(" OR ".join(one(x) for x in out[-1] + [i])) + 2 <= 500:
            out[-1].append(i)
        else:
            out.append([i])
    return [head + "(" + " OR ".join(one(x) for x in part) + ")" for part in out]


def _status_head(statuses: list[str]) -> str:
    return "(" + " OR ".join(f'entityStatus="{s}"' for s in statuses) + ") AND " if statuses else ""


async def _list_by(path: str, key: str, field: str, ids: list[str], head: str = "") -> list[dict[str, Any]]:
    """Every object whose `field` is one of `ids`, asked by id in parts (_by_ids), a few parts at once."""
    sem = asyncio.Semaphore(8)

    async def some(f: str) -> list[dict[str, Any]]:
        async with sem:
            return await _list(path, key, {"pageSize": 200, "filter": f})
    return [x for got in await asyncio.gather(*(some(f) for f in _by_ids(field, list(dict.fromkeys(ids)), head))) for x in got]


# The most each list method gives a page (a larger pageSize is refused as INVALID_ARGUMENT): insertion orders take 100.
PAGE_MAX = {"campaigns": 200, "insertionOrders": 100, "lineItems": 200, "creatives": 200}


async def _list(path: str, key: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    tok = None
    if key in PAGE_MAX and params.get("pageSize"):
        params = {**params, "pageSize": min(int(params["pageSize"]), PAGE_MAX[key])}
    for _ in range(500):
        page = await c.json("GET", f"{DV}/v4/{path}", headers=_auth(),
                            params={k: v for k, v in {**params, "pageToken": tok}.items() if v not in (None, "")})
        out += page.get(key) or []
        tok = page.get("nextPageToken")
        if not tok:
            break
        if current().left() < 10:
            raise TimeoutError
    else:
        S.cut(path.rsplit("/", 1)[-1], len(out))
    return out


def _aud_ids(group: Any, side: str) -> list[str]:
    """Audience ids in an audienceGroupDetails, on the included or excluded side (every *Id under it)."""
    out: list[str] = []

    def walk(x: Any) -> None:
        if isinstance(x, dict):
            for k, v in x.items():
                if k.endswith("AudienceId") or k in ("customListId", "combinedAudienceId", "googleAudienceId"):
                    out.append(str(v))
                else:
                    walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    for k, v in (group or {}).items():
        if k.startswith(side):
            walk(v)
    return out


TARGETING_CHUNK = 50        # DV360 refuses more than 50 line item ids in one bulkListAssignedTargetingOptions call
TARGETING_PARALLEL = 4


async def _targeting(aid: str, lis: list[str]) -> dict[str, dict[str, Any]]:
    """Geo, language, age, gender, device and audiences per line item (lineItems:bulkListAssignedTargetingOptions,
    50 line items per call, a few calls at once)."""
    flt = " OR ".join(f'targetingType="TARGETING_TYPE_{t}"' for t in DV_TARGETING)
    out: dict[str, dict[str, Any]] = {}
    sem = asyncio.Semaphore(TARGETING_PARALLEL)

    async def chunk(ids: list[str]) -> list[dict[str, Any]]:
        async with sem:
            return await _list(f"advertisers/{aid}/lineItems:bulkListAssignedTargetingOptions",
                               "lineItemAssignedTargetingOptions", {"lineItemIds": ids, "pageSize": 5000, "filter": flt})

    ids = list(dict.fromkeys(lis))                                  # a line item asked twice is read once
    got = await asyncio.gather(*(chunk(ids[i:i + TARGETING_CHUNK]) for i in range(0, len(ids), TARGETING_CHUNK)),
                               return_exceptions=True)
    failed = next((x for x in got if isinstance(x, BaseException)), None)
    if failed:                                                      # every call has ended first; one failed chunk fails the read, never a half-read advertiser
        raise failed
    parts = [x for x in got if not isinstance(x, BaseException)]
    for rows in parts:
        for r in rows:
            o = r.get("assignedTargetingOption") or {}
            t = out.setdefault(str(r.get("lineItemId")), {k: [] for k in (
                "countries", "regions", "cities", "languages", "ages", "genders", "devices", "audiences",
                "excluded_audiences")})
            kind = _strip(o.get("targetingType"), "TARGETING_TYPE_")
            if kind in GEO_BY_LIST:
                t["_geo_unknown"] = True                         # its places aren't all named here: QC must not read them as "only these"
            elif kind == "GEO_REGION":
                g = o.get("geoRegionDetails") or {}
                if not g.get("negative"):
                    gt, name = str(g.get("geoRegionType") or ""), str(g.get("displayName") or "").strip()
                    whole = gt.endswith("_COUNTRY")
                    if name and not whole:
                        t["cities" if gt.endswith("_CITY") else "regions"].append(name)
                    # the country is a code whatever the target is (a city's full name ends with its country); a country name with no code stays as it is
                    cc = K.country_of(name) if whole or "," in name else None
                    if name and (cc or whole):
                        t["countries"].append(cc or name)
            elif kind == "LANGUAGE" and not (o.get("languageDetails") or {}).get("negative"):
                t["languages"].append((o.get("languageDetails") or {}).get("displayName"))
            elif kind == "AGE_RANGE":
                t["ages"].append(str((o.get("ageRangeDetails") or {}).get("ageRange") or ""))
            elif kind == "GENDER":
                t["genders"].append(str((o.get("genderDetails") or {}).get("gender") or ""))
            elif kind == "DEVICE_TYPE":
                t["devices"].append(str(_strip((o.get("deviceTypeDetails") or {}).get("deviceType"), "DEVICE_TYPE_")
                                        or "").lower())
            elif kind == "AUDIENCE_GROUP":
                t["audiences"] += _aud_ids(o.get("audienceGroupDetails"), "included")
                t["excluded_audiences"] += _aud_ids(o.get("audienceGroupDetails"), "excluded")
    for t in out.values():
        t["countries"] = list(dict.fromkeys(t["countries"]))
        if t.pop("_geo_unknown", False) or not (t["countries"] or t["regions"] or t["cities"]):
            for k in ("countries", "regions", "cities"):    # set through a list, or no place set (serves everywhere): unknown, never "none"
                t.pop(k, None)
    return out


def _ages(ranges: list[str]) -> tuple[int | None, int | None]:
    lo, hi, plus = [], [], False
    for r in ranges:
        m = re.match(r"^AGE_RANGE_(\d+)_(\d+|PLUS)$", r)
        if m:
            lo.append(int(m.group(1)))
            plus = plus or m.group(2) == "PLUS"
            hi += [] if m.group(2) == "PLUS" else [int(m.group(2))]
    return (min(lo) if lo else None), (None if plus or not hi else max(hi))


def _gender(gs: list[str]) -> str | None:
    g = {x for x in gs if x in ("GENDER_MALE", "GENDER_FEMALE")}
    return None if not gs else "men" if g == {"GENDER_MALE"} else "women" if g == {"GENDER_FEMALE"} else "all"


@c.tool(deadline_arg="deadline")
async def get_setup(ctx: Context, account_id: str, levels: list[str] | None = None,
                    campaign_ids: list[str] | None = None, adset_ids: list[str] | None = None,
                    ad_ids: list[str] | None = None, statuses: list[str] | None = None, max_ads: int = 5000,
                    deadline: float | None = None, light: bool = False) -> dict[str, Any]:
    """light: names, status and dates only, no targeting read (what a picker needs; a big advertiser loads in seconds).
    Campaigns, line items (level adset; their insertion order in extra) and the creatives assigned to them (level
    ad, id "<line item>~<creative>") of one advertiser as they are set up: status, goals, bidding, budgets, flight
    dates, targeting, landing page (exit) URLs, trackers and creative review status. The shared setup shape
    (kit/setup.py), for quality checks."""
    aid = c.allow(account_id)
    if not _ID.match(aid):
        raise ToolError("account_id is a numeric DV360 advertiser id.")
    lv, want = S.levels_arg(levels), S.statuses_arg(statuses)
    cids, lids = _nums(campaign_ids, "campaign"), _nums(adset_ids, "line item")
    pairs = {str(a).strip() for a in ad_ids or []}
    _nums([x for p in pairs for x in p.split("~")], "ad")
    sts = [s for w in sorted(want) for s in DV_STATUS[w]]
    adv = await c.json("GET", f"{DV}/v4/advertisers/{aid}", headers=_auth())
    currency = (adv.get("generalConfig") or {}).get("currencyCode")
    base = f"advertisers/{aid}"
    camps: dict[str, dict[str, Any]] = {}
    # Asked ids are named in every filter (_list_by). A filter over 500 characters is refused, and dropping the ids instead pages through the whole
    # advertiser for every batch of campaigns QC asks for: a 1,000-campaign advertiser then never finishes.
    head = _status_head(sts)
    listed = await _list_by(f"{base}/campaigns", "campaigns", "campaignId", cids, head) if cids else \
        await _list(f"{base}/campaigns", "campaigns", {"pageSize": 200, "filter": _filter(sts)})
    for cp in listed:
        cid, st = str(cp.get("campaignId")), S.shared_status(cp.get("entityStatus"), DV_MAP)
        if (cids and cid not in cids) or not S.keep(st, want):
            continue
        g, fl = cp.get("campaignGoal") or {}, cp.get("campaignFlight") or {}
        pg = g.get("performanceGoal") or {}
        camps[cid] = S.obj(
            "campaign", id=cid, name=cp.get("displayName"), status=st,
            objective=_strip(g.get("campaignGoalType"), "CAMPAIGN_GOAL_TYPE_"),
            lifetime_budget=_micros(fl.get("plannedSpendAmountMicros")),
            start=_day((fl.get("plannedDates") or {}).get("startDate")),
            end=_day((fl.get("plannedDates") or {}).get("endDate")),
            extra={"performance_goal": _strip(pg.get("performanceGoalType"), "PERFORMANCE_GOAL_TYPE_"),
                   "performance_goal_amount": _micros(pg.get("performanceGoalAmountMicros")),
                   "frequency_cap": _cap(cp.get("frequencyCap"))})
    lines: dict[str, dict[str, Any]] = {}
    creative_ids: dict[str, list[str]] = {}
    youtube = 0
    if ("adset" in lv or "ad" in lv) and camps:
        path = f"{base}/lineItems"
        got = await _list_by(path, "lineItems", "lineItemId", lids, head) if lids else \
            await _list_by(path, "lineItems", "campaignId", list(camps), head) if cids else \
            await _list(path, "lineItems", {"pageSize": 200, "filter": _filter(sts)})
        raw = [li for li in got
               if str(li.get("campaignId")) in camps and (not lids or str(li.get("lineItemId")) in lids)
               and S.keep(S.shared_status(li.get("entityStatus"), DV_MAP), want)]
        ios: dict[str, dict[str, Any]] = {}
        # DV360 can't filter insertion orders by insertionOrderId: ask by the line items' campaigns, keep only their own
        want_io = {str(li.get("insertionOrderId")) for li in raw}
        for io_ in await _list_by(f"{base}/insertionOrders", "insertionOrders", "campaignId",
                                  [str(li.get("campaignId")) for li in raw]) if raw else []:
            if str(io_.get("insertionOrderId")) not in want_io:
                continue
            segs = (io_.get("budget") or {}).get("budgetSegments") or []
            days = [d for s in segs for d in (_day((s.get("dateRange") or {}).get("startDate")),
                                              _day((s.get("dateRange") or {}).get("endDate"))) if d]
            ios[str(io_.get("insertionOrderId"))] = {"name": io_.get("displayName"), "status": io_.get("entityStatus"),
                                                     "start": min(days) if days else None,
                                                     "end": max(days) if days else None}
        tg = await _targeting(aid, [str(li.get("lineItemId")) for li in raw]) if "adset" in lv and raw and not light else {}
        for li in raw:
            lid, cid, ioid = str(li.get("lineItemId")), str(li.get("campaignId")), str(li.get("insertionOrderId"))
            io_, t = ios.get(ioid, {}), tg.get(str(li.get("lineItemId")), {})
            bs = li.get("bidStrategy") or {}
            kind = next(iter(bs), None)
            bd = (bs.get(kind) if kind else None) or {}
            b, p, fl = li.get("budget") or {}, li.get("pacing") or {}, li.get("flight") or {}
            custom = fl.get("flightDateType") == "LINE_ITEM_FLIGHT_DATE_TYPE_CUSTOM"
            warn = [str(_strip(w, "LINE_ITEM_WARNING_MESSAGE_")) for w in li.get("warningMessages") or []]
            age_min, age_max = _ages(t.get("ages") or [])
            creative_ids[lid] = [str(x) for x in li.get("creativeIds") or []]
            if not creative_ids[lid] and str(li.get("lineItemType") or "").startswith("LINE_ITEM_TYPE_YOUTUBE"):
                youtube += 1                                         # YouTube line items keep their ads outside creativeIds: not read here
            lines[lid] = S.obj(
                "adset", id=lid, name=li.get("displayName"), campaign_id=cid,
                status=S.shared_status(li.get("entityStatus"), DV_MAP), delivery=warn[0] if warn else None,
                objective=camps[cid].get("objective"), bid_strategy=DV_BIDS.get(str(kind), kind),
                optimization_goal=_strip(bd.get("performanceGoalType"), "BIDDING_STRATEGY_PERFORMANCE_GOAL_TYPE_"),
                bid_amount=_micros(bd.get("bidAmountMicros") or bd.get("performanceGoalAmountMicros")
                                   or bd.get("maxAverageCpmBidAmountMicros")),
                daily_budget=_micros(p.get("dailyMaxMicros")) if p.get("pacingPeriod") == "PACING_PERIOD_DAILY" else None,
                lifetime_budget=_micros(b.get("maxAmount")) if b.get("budgetUnit") == "BUDGET_UNIT_CURRENCY" else None,
                start=_day((fl.get("dateRange") or {}).get("startDate")) if custom else io_.get("start"),
                end=_day((fl.get("dateRange") or {}).get("endDate")) if custom else io_.get("end"),
                countries=t.get("countries"), regions=t.get("regions"), cities=t.get("cities"),
                languages=t.get("languages"), age_min=age_min, age_max=age_max, genders=_gender(t.get("genders") or []),
                devices=t.get("devices"), audiences=t.get("audiences"), excluded_audiences=t.get("excluded_audiences"),
                frequency_cap=_cap(li.get("frequencyCap")),
                extra={"insertion_order_id": ioid, "insertion_order_name": io_.get("name"),
                       "insertion_order_status": S.shared_status(io_.get("status"), DV_MAP),
                       "line_item_type": _strip(li.get("lineItemType"), "LINE_ITEM_TYPE_"),
                       "budget_allocation": _strip(b.get("budgetAllocationType"), "LINE_ITEM_BUDGET_ALLOCATION_TYPE_"),
                       "pacing": _strip(p.get("pacingType"), "PACING_TYPE_"), "flight_inherited": not custom,
                       "warnings": warn})
    ads: list[dict[str, Any]] = []
    truncated = False
    if "ad" in lv and lines:
        wanted = [(lid, cr) for lid, crs in creative_ids.items() for cr in crs
                  if not pairs or f"{lid}~{cr}" in pairs or cr in pairs]
        # a creative can also be PAUSED or DRAFT, and a paused line item's creatives are wanted with it: ask only for
        # archived ones when that is all that is wanted, otherwise read every status and let `want` pick below
        # DV360 leaves archived ones out of a list with no entityStatus filter (and takes one status per filter): they are
        # asked for on their own when wanted
        ids = sorted({cr for _l, cr in wanted})
        heads = (["entityStatus=\"ENTITY_STATUS_ARCHIVED\" AND "] if "REMOVED" in want else []) + ([""] if want != {"REMOVED"} else [])
        crs = {str(x.get("creativeId")): x for head in heads
               for x in await _list_by(f"{base}/creatives", "creatives", "creativeId", ids, head)}
        cap = max(1, min(int(max_ads or 5000), 50000))
        for lid, crid in wanted:
            cr = crs.get(crid)
            st = S.shared_status((cr or {}).get("entityStatus"), DV_MAP)
            if not cr or not S.keep(st, want):
                continue
            if len(ads) >= cap:
                truncated = True
                break
            rv = cr.get("reviewStatus") or {}
            review = DV_REVIEW.get(str(rv.get("approvalStatus") or ""))
            if review == "APPROVED" and any(str(x.get("status")).endswith("REJECTED")
                                            for x in rv.get("exchangeReviewStatuses") or []):
                review = "LIMITED"
            exits = cr.get("exitEvents") or []
            link = next((e.get("url") for e in exits if e.get("type") == "EXIT_EVENT_TYPE_DEFAULT"), None) \
                or next((e.get("url") for e in exits if e.get("url")), None)
            asset = {str(a.get("role")): (a.get("asset") or {}).get("content") for a in cr.get("assets") or []}
            dim = cr.get("dimensions") or {}
            cm = cr.get("cmTrackingAd") or {}
            ads.append(S.obj(
                "ad", id=f"{lid}~{crid}", name=cr.get("displayName"), campaign_id=lines[lid]["campaign_id"],
                adset_id=lid, status=st, delivery=_strip(rv.get("approvalStatus"), "APPROVAL_STATUS_"),
                review_status=review, format=(_strip(cr.get("creativeType"), "CREATIVE_TYPE_") or "").lower() or None,
                headline=asset.get("ASSET_ROLE_HEADLINE") or asset.get("ASSET_ROLE_LONG_HEADLINE"),
                body=asset.get("ASSET_ROLE_BODY") or asset.get("ASSET_ROLE_LONG_BODY"),
                cta=asset.get("ASSET_ROLE_CALL_TO_ACTION"), link_url=link,
                extra={"creative_id": crid, "creative_type": _strip(cr.get("creativeType"), "CREATIVE_TYPE_"),
                       "dimensions": f"{dim['widthPixels']}x{dim['heightPixels']}"
                       if dim.get("widthPixels") and dim.get("heightPixels") else None,
                       "exit_urls": [e.get("url") for e in exits if e.get("url")],
                       "tracker_urls": [str(u) for u in cr.get("trackerUrls") or []]
                       + [str(u.get("url")) for u in cr.get("thirdPartyUrls") or [] if u.get("url")],
                       "hosting_source": _strip(cr.get("hostingSource"), "HOSTING_SOURCE_"),
                       "cm_placement_id": str(cm.get("cmPlacementId") or cr.get("cmPlacementId") or "") or None,
                       "creative_review": _strip(rv.get("creativeAndLandingPageReviewStatus"), "REVIEW_STATUS_"),
                       "exchanges_rejected": [_strip(x.get("exchange"), "EXCHANGE_") for x in
                                              rv.get("exchangeReviewStatuses") or []
                                              if str(x.get("status")).endswith("REJECTED")]}))
    if youtube:
        current().notes.append(f"{youtube} YouTube line item{'' if youtube == 1 else 's'}: their ads aren't read, so creative rules "
                               "don't cover them.")
    return S.setup_result("account_id", aid, currency=currency, labels=SETUP_LABELS,
                          campaigns=list(camps.values()) if "campaign" in lv else [],
                          adsets=list(lines.values()) if "adset" in lv else [], ads=ads, truncated=truncated)


try:                                    # more tools, registered on this module's `c` (see their docstrings)
    from . import analysis, catalog, lists
except ImportError:                     # loaded by file path (a test): the package by name
    from dv360 import analysis, catalog, lists
_ME = sys.modules.get(__name__) or SimpleNamespace(**globals())     # a test may load this file without registering it
catalog.register(c, _ME)
analysis.register(c, _ME)
lists.register(c, _ME)


def main() -> None:
    c.run(8000)


if __name__ == "__main__":
    main()
