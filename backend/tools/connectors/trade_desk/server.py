"""The Trade Desk connector (MCP server). Read-only.

Tools:
- list_accounts: the advertisers this token can read, across its partners (Platform API v3, REST)
- run_report: run a My Reports template once for these advertisers and dates (a one-time report schedule) and wait
  for it up to `wait_s`; returns the rows, or {status: "running", report_ref} to collect later
- get_report: wait for a report started earlier (report_ref) and return its rows when it's done
- get_setup: campaigns, ad groups and their creatives as they are set up, in the shared setup shape (kit/setup.py)
  for QC (ad = one creative in one ad group: creatives belong to the advertiser and ad groups list them)

The person's API token (generated in The Trade Desk, sent as TTD-Auth) arrives as X-Platform-Token.
My Reports can only run a template made in The Trade Desk UI: its id comes from TTD_REPORT_TEMPLATE_ID (per level:
TTD_REPORT_TEMPLATE_ID_<LEVEL>) or the call's template_id. venxr adds rows up to the level asked for, so one template
at creative x day level serves every level.
Rows use venxr's shared column names (account_id = advertiser id, campaign, adset = ad group, ad = creative).
"""
from __future__ import annotations

import asyncio
import csv
import io
import os
import re
import secrets
from datetime import date, timedelta
from typing import Any
from urllib.parse import urlparse

from kit import ApiError, Connector, Context, ToolError, current
from kit import describe as D
from kit import setup as S

BASE = os.getenv("TTD_API_BASE", "https://api.thetradedesk.com/v3").rstrip("/")
REPORT_HOSTS = {h.strip() for h in os.getenv("TTD_REPORT_HOSTS", "api.thetradedesk.com").split(",") if h.strip()}
POLL_S = float(os.getenv("TTD_POLL_S", "5"))
TIMEZONE = os.getenv("TTD_REPORT_TIMEZONE", "UTC")
MAX_DAYS = int(os.getenv("TTD_MAX_DAYS", "365"))
PAGE = 100
_ID = re.compile(r"^[A-Za-z0-9]{1,32}$")
_TEMPLATE = re.compile(r"^\d{1,20}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_REF = re.compile(r"^(\d{1,20}):(account|campaign|adset|ad):([01])$")

c = Connector("trade_desk", "The Trade Desk", account_key="account_id",
              instructions="Read-only access to The Trade Desk: advertisers and My Reports performance reports.")

LEVELS = ("account", "campaign", "adset", "ad")
KEYS = {"account": [], "campaign": ["campaign_id"], "adset": ["campaign_id", "adset_id"],
        "ad": ["campaign_id", "adset_id", "ad_id"]}
NAME = {"campaign_id": "campaign_name", "adset_id": "adset_name", "ad_id": "ad_name"}
LABEL = {"campaign_id": "Campaign ID", "adset_id": "Ad Group ID", "ad_id": "Creative ID"}
# My Reports CSV header (lower case) -> shared column name. Anything else becomes snake_case of its header.
COLUMNS = {
    "date": "date", "day": "date",
    "advertiser id": "account_id", "advertiser": "account_name", "advertiser name": "account_name",
    "advertiser currency code": "currency", "advertiser currency": "currency",
    "campaign id": "campaign_id", "campaign": "campaign_name", "campaign name": "campaign_name",
    "ad group id": "adset_id", "ad group": "adset_name", "ad group name": "adset_name",
    "creative id": "ad_id", "creative": "ad_name", "creative name": "ad_name",
    "impressions": "impressions", "clicks": "clicks",
    "advertiser cost (adv currency)": "spend", "advertiser cost (usd)": "spend_usd",
    "partner cost (adv currency)": "partner_cost", "media cost (adv currency)": "media_cost",
    "all last click + view conversions": "conversions", "total click + view conversions": "conversions",
    "all last click + view revenue": "conversion_value", "total click + view revenue": "conversion_value",
    "player views": "video_views", "player starts": "video_starts",
    "player completed views": "video_completions", "completed player views": "video_completions",
}
_INT = {"impressions", "clicks", "video_views", "video_starts", "video_completions"}
_DIMS = {"account_id", "account_name", "currency", "date", "campaign_id", "campaign_name", "adset_id",
         "adset_name", "ad_id", "ad_name"}
_RATE = re.compile(r"(^|_)(ctr|cpm|cpc|cpa|cpcv|ecpm|roas|vcr|rate|ratio|pct|percent|percentage|avg|average)(_|$)")
_DONE, _FAILED = {"complete", "completed"}, {"failed", "cancelled", "canceled", "error"}
TEMPLATE_HELP = ("Create a My Reports template in The Trade Desk with the columns Date, Advertiser ID, Advertiser, "
                 "Advertiser Currency Code, Campaign ID, Campaign, Ad Group ID, Ad Group, Creative ID, Creative, "
                 "Impressions, Clicks, Advertiser Cost (Adv Currency) and All Last Click + View Conversions, and "
                 "set its id as TTD_REPORT_TEMPLATE_ID (or pass template_id).")


def _auth() -> dict[str, str]:
    return {"TTD-Auth": current().token}


def _message(r: Any) -> str:
    """The Trade Desk's error body: {"Message": ..., "ErrorDetails": [{"Property": ..., "Reasons": [...]}]}."""
    try:
        body = r.json()
    except ValueError:
        return (r.text or "").strip()[:200] or f"HTTP {r.status_code}"
    if not isinstance(body, dict):
        return f"HTTP {r.status_code}"
    msg = str(body.get("Message") or body.get("message") or f"HTTP {r.status_code}")
    for d in body.get("ErrorDetails") or []:
        reasons = "; ".join(str(x) for x in (d or {}).get("Reasons") or [])
        if reasons:
            return f"{msg} ({d.get('Property') or 'request'}: {reasons})"[:300]
    return msg[:300]


async def _api(method: str, path: str, body: dict[str, Any] | None = None, retries: int = 3) -> Any:
    r = await c.request(method, f"{BASE}{path}", headers=_auth(), json=body, retries=retries,
                        ok=(400, 401, 403, 404, 409, 422))
    if r.status_code >= 400:
        raise ApiError(_message(r), r.status_code)
    try:
        return r.json() if r.content else {}
    except ValueError:
        raise ApiError("the API sent an answer that isn't JSON", r.status_code) from None


async def _pages(path: str, body: dict[str, Any], limit: int = 50) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for _ in range(limit):
        page = await _api("POST", path, {**body, "PageStartIndex": len(out), "PageSize": PAGE})
        got = page.get("Result") or []
        out += got
        total = page.get("TotalFilteredCount")
        if not got or (isinstance(total, int) and len(out) >= total) or (total is None and len(got) < PAGE):
            break
    else:
        S.cut(path.rsplit("/", 1)[-1], len(out))
    return out


# ----------------------------------------------------------------------------- accounts
@c.tool()
async def list_accounts(ctx: Context) -> dict[str, Any]:
    """Every Trade Desk advertiser this token can read, with its partner, currency and status."""
    fixed = [p.strip() for p in current().header("x-partner-id").split(",") if p.strip()]
    if fixed:
        partners = [{"PartnerId": p} for p in fixed if _ID.match(p)]
    else:
        try:
            partners = await _pages("/partner/query", {})
        except ApiError as e:
            if e.status in (403, 404):
                raise ToolError("The Trade Desk didn't list this token's partners. Set the partner id "
                                "(X-Partner-Id) for this connection.") from None
            raise
    out: list[dict[str, Any]] = []
    sem = asyncio.Semaphore(4)

    async def per_partner(p: dict[str, Any]) -> None:
        pid = str(p.get("PartnerId") or "")
        async with sem:
            try:
                advs = await _pages("/advertiser/query/partner", {"PartnerId": pid})
            except ApiError as e:
                if e.status == 401:
                    raise
                current().notes.append(f"Partner {p.get('PartnerName') or pid}: {e}")
                return
        for a in advs:
            out.append({"id": str(a.get("AdvertiserId")), "name": a.get("AdvertiserName"),
                        "currency": a.get("CurrencyCode"), "timezone": None, "status": a.get("Availability"),
                        "partner_id": str(a.get("PartnerId") or pid), "partner_name": p.get("PartnerName")})
    await asyncio.gather(*(per_partner(p) for p in partners[:100] if p.get("PartnerId")))
    out = c.only_allowed(sorted(out, key=lambda a: (str(a.get("partner_name")), str(a.get("name")), a["id"])))
    return {"accounts": out, "count": len(out)}


# ----------------------------------------------------------------------------- reports
def _snake(h: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", h.lower()).strip("_")


def _num(v: str) -> float | None:
    s = v.strip().replace(",", "").replace(" ", "")
    pct = s.endswith("%")
    try:
        f = float(s.rstrip("%"))
    except ValueError:
        return None
    return f / 100 if pct else f


def _day(v: str) -> str:
    """ISO dates as they are; d/m/yyyy (the International date format the schedule asks for) to YYYY-MM-DD."""
    v = v.strip()
    m = re.match(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})", v)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    m = re.match(r"^(\d{1,2})[/.](\d{1,2})[/.](\d{4})", v)
    if m:
        return f"{int(m.group(3)):04d}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
    return v


def parse_csv(text: str) -> tuple[list[str], list[dict[str, Any]]]:
    """A My Reports file: one header row, then data rows (CSV; TSV is read too). Returns (columns, rows)."""
    lines = text.lstrip("﻿")
    first = lines.split("\n", 1)[0]
    reader = csv.reader(io.StringIO(lines), delimiter="\t" if first.count("\t") > first.count(",") else ",")
    header: list[str] | None = None
    rows: list[dict[str, Any]] = []
    for rec in reader:
        if not rec or not any(x.strip() for x in rec):
            continue
        if header is None:
            header = [COLUMNS.get(h.strip().lower(), _snake(h)) for h in rec]
            if "spend" not in header and "spend_usd" in header:
                header = ["spend" if h == "spend_usd" else h for h in header]
                header.append("_usd")
            continue
        row: dict[str, Any] = {}
        for name, v in zip(header, rec):
            if name == "date":
                row[name] = _day(v)
            elif name in _DIMS or name.endswith("_id") or name.endswith("_name"):
                row[name] = v.strip()
            else:
                n = _num(v)
                row[name] = v.strip() if n is None else n
        if "_usd" in header:
            row["currency"] = "USD"
        rows.append(row)
    return [h for h in (header or []) if h != "_usd"], rows


def _rollup(cols: list[str], raw: list[dict[str, Any]], level: str, by_day: bool,
            accounts: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Add the template's rows up to the level asked for (and per day or over the whole range)."""
    keys = [k for k in KEYS[level] if k in cols]
    deeper = {k for lv in LEVELS[LEVELS.index(level) + 1:] for k in KEYS[lv]} - set(KEYS[level])
    drop = deeper | {NAME[k] for k in deeper} | ({"date"} if not by_day else set())
    groups: dict[tuple, dict[str, Any]] = {}
    count: dict[tuple, int] = {}
    rates: set[str] = set()
    only = next(iter(accounts)) if len(accounts) == 1 and "account_id" not in cols else ""
    for r in raw:
        aid = str(r.get("account_id") or only).strip()
        if not aid:
            continue                                    # a totals row
        if aid not in accounts:
            raise ToolError("The report included advertisers that weren't asked for.")
        key = (aid, r.get("date") if by_day else None, *(str(r.get(k) or "") for k in keys))
        acc = accounts[aid]
        g = groups.get(key)
        if g is None:
            g = groups[key] = {"account_id": aid, "account_name": r.get("account_name") or acc.get("name"),
                               "currency": r.get("currency") or acc.get("currency")}
            if by_day:
                g["date"] = r.get("date")
            for k in keys:
                g[k] = str(r.get(k) or "")
                g[NAME[k]] = r.get(NAME[k])
            count[key] = 0
        count[key] += 1
        for name, v in r.items():
            if (name in g and name in _DIMS) or name in drop or name in ("account_id", "date") or v == "":
                continue
            if isinstance(v, float):
                if _RATE.search(name):
                    rates.add(name)
                prev = g.get(name)
                g[name] = (prev if isinstance(prev, float) else 0.0) + v
            elif count[key] == 1:
                g[name] = v
            elif g.get(name) != v:
                g[name] = None                          # a dimension that differs inside the group
    rows = []
    for key, g in groups.items():
        for name in list(g):
            if g[name] is None and name not in _DIMS:
                del g[name]
            elif name in rates and count[key] > 1:
                del g[name]
            elif name in _INT and isinstance(g[name], float):
                g[name] = int(round(g[name]))
            elif isinstance(g[name], float):
                g[name] = round(g[name], 4)
        rows.append(g)
    if rates and any(n > 1 for n in count.values()):
        current().notes.append(f"Rate columns ({', '.join(sorted(rates))}) were left out: they can't be added up. "
                               "Work them out from the totals.")
    rows.sort(key=lambda x: (x["account_id"], str(x.get("date") or ""), *(str(x.get(k)) for k in keys)))
    return rows


async def _download(url: str) -> str:
    if "://" not in url:
        url = "https://" + url.lstrip("/")             # the API gives its own links without a scheme
    u = urlparse(url)
    local = u.hostname in ("127.0.0.1", "localhost") and u.hostname in REPORT_HOSTS
    if u.hostname not in REPORT_HOSTS or not (u.scheme == "https" or (u.scheme == "http" and local)):
        raise ToolError("The Trade Desk sent a report link venxr doesn't download from.")
    r = await c.request("GET", url, headers=_auth(), ok=(401, 403, 404, 410))
    if r.status_code >= 400:
        raise ApiError("couldn't download the report: " + _message(r), r.status_code)
    return r.content.decode("utf-8-sig", errors="replace")


async def _forget(sid: str) -> None:
    try:
        await _api("DELETE", f"/myreports/reportschedule/{sid}", retries=0)
    except (ApiError, TimeoutError):
        pass                                            # a finished one-time schedule is harmless


async def _wait(sid: str, level: str, by_day: bool, accounts: dict[str, dict[str, Any]],
                wait_s: float) -> dict[str, Any]:
    ref = f"{sid}:{level}:{int(by_day)}"
    end = min(current().left() - 10, max(0.0, wait_s))
    t0 = asyncio.get_running_loop().time()
    while True:
        page = await _api("POST", "/myreports/reportexecution/query/advertisers",
                          {"AdvertiserIds": sorted(accounts), "ReportScheduleIds": [int(sid)],
                           "PageStartIndex": 0, "PageSize": 10})
        runs = [x for x in page.get("Result") or [] if str(x.get("ReportScheduleId", sid)) == sid]
        run = max(runs, key=lambda x: int(x.get("ReportExecutionId") or 0), default=None)
        state = str((run or {}).get("ReportExecutionState") or "")
        if state.lower() in _DONE:
            urls = [d.get("DownloadURL") for d in run.get("ReportDeliveries") or [] if d.get("DownloadURL")]
            if not urls:
                raise ToolError("The Trade Desk finished the report but gave no download link.")
            cols, raw = parse_csv(await _download(str(urls[0])))
            await _forget(sid)
            if len(accounts) > 1 and "account_id" not in cols:
                raise ToolError("The report template has no Advertiser ID column, so advertisers can't be told "
                                "apart. Add it to the template in The Trade Desk.")
            if by_day and "date" not in cols:
                raise ToolError("The report template has no Date column, so it can't give rows per day. Add it "
                                "to the template in The Trade Desk.")
            for k in KEYS[level][-1:]:
                if k not in cols:
                    raise ToolError(f"The report template has no {LABEL[k]} column, so it can't give {level} rows. "
                                    "Add it, or use a template made for this level.")
            rows = _rollup(cols, raw, level, by_day, accounts)
            cur = sorted({str(r["currency"]) for r in rows if r.get("currency")})
            return c.rows_out(rows, status="done", report_ref=ref, level=level,
                              currency=cur[0] if len(cur) == 1 else None)
        if state.lower() in _FAILED:
            await _forget(sid)
            raise ToolError("The Trade Desk couldn't build this report. Try fewer advertisers or a shorter "
                            "date range.")
        if asyncio.get_running_loop().time() - t0 + POLL_S > end:
            return {"status": "running", "report_ref": ref, "state": state or "Pending",
                    "note": "The Trade Desk is still building this report. Collect it later with "
                            "get_report(report_ref)."}
        await asyncio.sleep(POLL_S)


def _accounts(accounts: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for a in accounts or []:
        if not isinstance(a, dict):
            raise ToolError("accounts must be the account objects list_accounts returned.")
        aid = c.allow(a.get("id"))
        if not _ID.match(aid):
            raise ToolError(f"'{aid}' isn't a Trade Desk advertiser id.")
        out[aid] = a
    if not out:
        raise ToolError("Which advertisers? Pass accounts from list_accounts.")
    if len(out) > 50:
        raise ToolError("Up to 50 advertisers per report.")
    return out


def _template(level: str, template_id: str | None) -> int:
    tid = str(template_id or os.getenv(f"TTD_REPORT_TEMPLATE_ID_{level.upper()}") or
              os.getenv("TTD_REPORT_TEMPLATE_ID", "")).strip()
    if not tid:
        raise ToolError(f"No My Reports template is set for {level} reports. {TEMPLATE_HELP}")
    if not _TEMPLATE.match(tid):
        raise ToolError("template_id must be a numeric My Reports template id.")
    return int(tid)


@c.tool(deadline_arg="deadline")
async def run_report(ctx: Context, accounts: list[dict[str, Any]], start_date: str, end_date: str,
                     level: str = "campaign", by_day: bool = False, template_id: str | None = None,
                     wait_s: float = 40, deadline: float | None = None) -> dict[str, Any]:
    """Run The Trade Desk's My Reports for these advertisers (the account objects from list_accounts) and wait up
    to wait_s. level: account (advertiser), campaign, adset (ad group) or ad (creative). Returns rows when it's
    done, otherwise {status: running, report_ref}. template_id overrides the configured My Reports template."""
    accs = _accounts(accounts)
    if level not in LEVELS:
        raise ToolError("level must be account, campaign, adset (ad group) or ad (creative).")
    for d in (start_date, end_date):
        if not _DATE.match(str(d)):
            raise ToolError(f"'{d}' isn't a YYYY-MM-DD date.")
    start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
    span = (end - start).days + 1
    if span < 1 or span > MAX_DAYS:
        raise ToolError(f"The date range must be 1 to {MAX_DAYS} days, start before end.")
    # the person's own template, saved with their connection (passed back on each account), when the call has none
    saved = next((str(a.get("template_id")) for a in accounts or [] if isinstance(a, dict) and a.get("template_id")), None)
    tid = _template(level, template_id or saved)
    body = {"ReportScheduleName": f"venxr {level} {start_date}..{end_date} {secrets.token_hex(3)}",
            "ReportTemplateId": tid, "ReportFileFormat": "CSV", "ReportFrequency": "Once",
            "ReportDateRange": "Custom", "StartDateInclusive": f"{start_date}T00:00:00",
            "EndDateExclusive": f"{(end + timedelta(days=1)).isoformat()}T00:00:00", "TimeZone": TIMEZONE,
            "ReportDateFormat": "International", "ReportNumericFormat": "US", "IncludeHeaders": True,
            "AdvertiserFilters": sorted(accs)}
    s = await _api("POST", "/myreports/reportschedule", body)
    sid = str(s.get("ReportScheduleId") or "")
    if not sid.isdigit():
        raise ToolError("The Trade Desk didn't start the report.")
    return await _wait(sid, level, by_day, accs, wait_s)


@c.tool(deadline_arg="deadline")
async def get_report(ctx: Context, report_ref: str, accounts: list[dict[str, Any]], wait_s: float = 40,
                     deadline: float | None = None) -> dict[str, Any]:
    """Wait for a report started with run_report (its report_ref and the same accounts)."""
    m = _REF.match(str(report_ref or ""))
    if not m:
        raise ToolError("report_ref isn't one this connector gave out.")
    accs = _accounts(accounts)
    return await _wait(m.group(1), m.group(2), m.group(3) == "1", accs, wait_s)


# ----------------------------------------------------------------------------- setup for QC (kit/setup.py)
SETUP_LABELS = {"campaign": "Campaign", "adset": "Ad group", "ad": "Creative"}
T_STATUS = {"AVAILABLE": "ACTIVE"}
T_REVIEW = {"APPROVED": "APPROVED", "PENDING": "PENDING", "PENDINGREVIEW": "PENDING", "INREVIEW": "PENDING",
            "SUBMITTED": "PENDING", "REJECTED": "REJECTED", "DENIED": "REJECTED", "DISAPPROVED": "REJECTED"}


def _money(v: Any) -> float | None:
    v = v.get("Amount") if isinstance(v, dict) else v
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _until(v: Any) -> str | None:
    """An exclusive end (midnight of the next day) as the last day it covers."""
    s = str(v or "")
    if not s:
        return None
    if s[10:].strip("TZ:0. ") == "":
        return (date.fromisoformat(s[:10]) - timedelta(days=1)).isoformat()
    return s[:10]


def _audit(cr: dict[str, Any]) -> str | None:
    """Creative audit: one status, or one per supply vendor (approved by some, rejected by others = LIMITED)."""
    one = cr.get("AuditStatus") or cr.get("CreativeAuditStatus") or cr.get("ApprovalStatus")
    many = cr.get("CreativeAuditStatuses") or cr.get("AuditStatuses") or []
    got = {T_REVIEW.get(re.sub(r"[^A-Z]", "", str(x).upper())) for x in [one] if x} | {
        T_REVIEW.get(re.sub(r"[^A-Z]", "", str(m.get("Status") or m.get("AuditStatus") or "").upper()))
        for m in many if isinstance(m, dict)}
    got.discard(None)
    if "REJECTED" in got:
        return "LIMITED" if "APPROVED" in got else "REJECTED"
    return "PENDING" if "PENDING" in got else "APPROVED" if got else None


def _creative(cr: dict[str, Any]) -> tuple[str | None, dict[str, Any]]:
    """The creative's format (its *Attributes block) and that block."""
    for k, v in cr.items():
        if k.endswith("Attributes") and isinstance(v, dict) and v:
            return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", k.removesuffix("Attributes")).lower() or None, v
    return None, {}


def _ttd_ids(vals: list[str] | None, what: str) -> set[str]:
    out = {str(v).strip() for v in vals or []}
    if any(not _ID.match(x.split("~")[-1]) for x in out):
        raise ToolError(f"{what}: Trade Desk ids only.")
    return out


def _x(**kw: Any) -> dict[str, Any]:
    return {k: v for k, v in kw.items() if v not in (None, "", [])}


def _camp_obj(cp: dict[str, Any]) -> dict[str, Any]:
    fl = cp.get("CampaignFlights") or []
    today = date.today().isoformat()
    now = next((f for f in fl if str(f.get("StartDateInclusiveUTC"))[:10] <= today < str(f.get("EndDateExclusiveUTC"))[:10]),
               fl[0] if fl else {})
    starts = sorted(str(f.get("StartDateInclusiveUTC"))[:10] for f in fl if f.get("StartDateInclusiveUTC"))
    ends = sorted(str(f.get("EndDateExclusiveUTC")) for f in fl if f.get("EndDateExclusiveUTC"))
    goal = cp.get("PrimaryGoal") or {}
    return S.obj(
        "campaign", id=cp.get("CampaignId"), name=cp.get("CampaignName"),
        status=S.shared_status(cp.get("Availability"), T_STATUS), delivery=str(cp.get("Availability") or "").upper() or None,
        objective=cp.get("Objective") or next((k for k, v in goal.items() if v not in (None, False)), None),
        daily_budget=_money(now.get("DailyTargetInAdvertiserCurrency")) if fl else _money(cp.get("DailyBudget")),
        lifetime_budget=sum(_money(f.get("BudgetInAdvertiserCurrency")) or 0 for f in fl) or None if fl
        else _money(cp.get("Budget")),
        start=starts[0] if starts else str(cp.get("StartDate") or "")[:10] or None,
        end=_until(ends[-1]) if ends else str(cp.get("EndDate") or "")[:10] or None,
        extra=_x(pacing_mode=cp.get("PacingMode"), primary_channel=cp.get("PrimaryChannel"), flights=len(fl) or None))


def _group_obj(ag: dict[str, Any], cp: dict[str, Any]) -> dict[str, Any]:
    rtb = ag.get("RTBAttributes") or {}
    bud, aud, roi = rtb.get("BudgetSettings") or {}, rtb.get("AudienceTargeting") or {}, rtb.get("ROIGoal") or {}
    freq = rtb.get("FrequencySettings") or ag.get("FrequencySettings")
    archived = str(ag.get("Availability") or "").lower() == "archived" or ag.get("IsArchived")
    status = "REMOVED" if archived else "ACTIVE" if ag.get("IsEnabled") else "PAUSED"
    goal = next((k for k, v in roi.items() if v not in (None, False, {})), None)
    return S.obj(
        "adset", id=ag.get("AdGroupId"), name=ag.get("AdGroupName"), campaign_id=cp["id"], status=status,
        delivery="ARCHIVED" if archived else "ENABLED" if ag.get("IsEnabled") else "DISABLED",
        objective=ag.get("FunnelLocation") or cp.get("objective"),
        optimization_goal=re.sub(r"(InAdvertiserCurrency|Goal)$", "", goal) if goal else None,
        bid_amount=_money(rtb.get("BaseBidCPM")), daily_budget=_money(bud.get("DailyBudget")),
        lifetime_budget=_money(bud.get("Budget")),
        audiences=[aud["AudienceId"]] if aud.get("AudienceId") else None,
        frequency_cap=bool((freq or {}).get("FrequencyCap")) if isinstance(freq, dict) else None,
        extra=_x(channel=ag.get("Channel"), max_bid_cpm=_money(rtb.get("MaxBidCPM")),
                 creative_ids=[str(x) for x in rtb.get("CreativeIds") or ag.get("CreativeIds") or []]))


def _group_status(ag: dict[str, Any]) -> str:
    if str(ag.get("Availability") or "").lower() == "archived" or ag.get("IsArchived"):
        return "ARCHIVED"
    return "ENABLED" if ag.get("IsEnabled") else "DISABLED"


@c.tool()
async def list_objects(ctx: Context, account_id: str, level: str, parent_id: str | None = None,
                       statuses: list[str] | None = None, after: str | None = None, limit: int = 100) -> dict[str, Any]:
    """One level of an advertiser, one page at a time: campaigns, or ad groups (level adset; parent_id: a campaign).
    Each item: id, name, status (a campaign's availability: AVAILABLE, ARCHIVED, ...; an ad group's ENABLED, DISABLED
    or ARCHIVED) and parent_id. statuses keeps only those. Pass next_after back as after."""
    adv = c.allow(account_id)
    if level not in ("campaign", "adset"):
        raise ToolError("level must be campaign or adset (ad group).")
    if parent_id is not None and level == "campaign":
        raise ToolError("Campaigns have no parent_id.")
    start = int(after) if str(after or "").isdigit() else 0
    size = max(1, min(int(limit), PAGE))
    path, body = (("/adgroup/query/campaign", {"CampaignId": str(parent_id)}) if level == "adset" and parent_id else
                  ("/adgroup/query/advertiser" if level == "adset" else "/campaign/query/advertiser", {"AdvertiserId": adv}))
    page = await _api("POST", path, {**body, "PageStartIndex": start, "PageSize": size})
    got = page.get("Result") or []
    want = {str(v).upper() for v in statuses or []}
    items = []
    for o in got:
        if level == "campaign":
            it = {"id": str(o.get("CampaignId")), "name": o.get("CampaignName") or "",
                  "status": str(o.get("Availability") or "").upper(), "parent_id": None}
        else:
            it = {"id": str(o.get("AdGroupId")), "name": o.get("AdGroupName") or "", "status": _group_status(o),
                  "parent_id": str(o.get("CampaignId") or "") or None}
        if not want or it["status"] in want:
            items.append(it)
    total = page.get("TotalFilteredCount")
    more = bool(got) and (start + len(got) < total if isinstance(total, int) else len(got) == size)
    return {"account_id": adv, "level": level, "items": items, "next_after": str(start + len(got)) if more else None}


# What The Trade Desk is for venxr (kit/describe.py): its levels, money unit and how list_objects lists them.
D.register(c, D.describe_answer(
    label="The Trade Desk", color="#0072ce", money="major",
    paging={"cursor_out": "next_after", "cursor_in": "after"},
    levels=[{"key": "campaign", "label": "Campaign", "parent": None},
            {"key": "adset", "label": "Ad group", "parent": "campaign", "parent_field": "parent_id"}],
    list_tool="list_objects",
    inputs={"account": "account_id", "level": "level", "parent": "parent_id", "statuses": "statuses", "cursor": "after"},
    items="items", status="status", active=["AVAILABLE", "ENABLED"]))


@c.tool(deadline_arg="deadline")
async def get_setup(ctx: Context, account_id: str, levels: list[str] | None = None,
                    campaign_ids: list[str] | None = None, adset_ids: list[str] | None = None,
                    ad_ids: list[str] | None = None, statuses: list[str] | None = None, max_ads: int = 5000,
                    deadline: float | None = None) -> dict[str, Any]:
    """Campaigns, ad groups (level adset) and creatives (level ad: one per creative in each ad group, id
    "<ad group>~<creative>") of one advertiser as they are set up: availability, flights and budgets, bids, goals,
    audience, clickthrough and landing page URLs and creative audit status. The shared setup shape (kit/setup.py)."""
    adv = c.allow(account_id)
    if not _ID.match(adv):
        raise ToolError(f"'{adv}' isn't a Trade Desk advertiser id.")
    lv, want = S.levels_arg(levels), S.statuses_arg(statuses)
    cids, gids = _ttd_ids(campaign_ids, "campaign_ids"), _ttd_ids(adset_ids, "adset_ids")
    aids = _ttd_ids(ad_ids, "ad_ids")
    info = await _api("GET", f"/advertiser/{adv}")
    camps: dict[str, dict[str, Any]] = {}
    if cids and len(cids) <= 5:                        # a few campaigns: read just those
        async def one(cid: str) -> dict[str, Any] | None:
            try:
                return await _api("GET", f"/campaign/{cid}")
            except ApiError as e:
                if e.status != 404:
                    raise
                return None
        rows = [r for r in await S.bounded(sorted(cids), one, 5) if r is not None]
    else:
        rows = await _pages("/campaign/query/advertiser", {"AdvertiserId": adv}, limit=500)
    for cp in rows:
        if str(cp.get("AdvertiserId") or adv) != adv:
            continue
        o = _camp_obj(cp)
        if (not cids or o["id"] in cids) and S.keep(o.get("status"), want):
            camps[o["id"]] = o
    groups: dict[str, dict[str, Any]] = {}
    if camps and ("adset" in lv or "ad" in lv):
        if cids and len(camps) <= 5:                   # a few campaigns: only their ad groups
            parts = await S.bounded(list(camps), lambda cid: _pages("/adgroup/query/campaign", {"CampaignId": cid}, limit=500), 5)
            rows = [ag for part in parts for ag in part]
        else:
            rows = await _pages("/adgroup/query/advertiser", {"AdvertiserId": adv}, limit=1000)
        for ag in rows:
            cp = camps.get(str(ag.get("CampaignId")))
            if cp is None:
                continue
            o = _group_obj(ag, cp)
            if (not gids or o["id"] in gids) and S.keep(o.get("status"), want):
                groups[o["id"]] = o
    ads: list[dict[str, Any]] = []
    truncated = False
    if groups and "ad" in lv:
        cap = max(1, min(int(max_ads or 5000), 50000))
        creatives = {str(cr.get("CreativeId")): cr
                     for cr in await _pages("/creative/query/advertiser", {"AdvertiserId": adv}, limit=1000)}
        for gid, g in groups.items():
            for crid in (g.get("extra") or {}).get("creative_ids") or []:
                cr = creatives.get(crid)
                aid = f"{gid}~{crid}"
                if cr is None or (aids and aid not in aids and crid not in aids):
                    continue
                st = S.shared_status(cr.get("Availability"), T_STATUS) or ("REMOVED" if cr.get("IsArchived") else "ACTIVE")
                if not S.keep(st, want):
                    continue
                if len(ads) >= cap:
                    truncated = True
                    break
                fmt, at = _creative(cr)
                lp = at.get("LandingPageUrl") or (at.get("LandingPageUrls") or [None])[0]
                ads.append(S.obj(
                    "ad", id=aid, name=cr.get("CreativeName"), campaign_id=g["campaign_id"], adset_id=gid, status=st,
                    delivery=str(cr.get("Availability") or "").upper() or None, review_status=_audit(cr), format=fmt,
                    headline=at.get("Title") or at.get("ShortTitle") or at.get("LongTitle"),
                    body=at.get("ShortDescription") or at.get("LongDescription") or at.get("Description"),
                    cta=at.get("CallToAction"), link_url=at.get("ClickthroughUrl") or lp,
                    extra=_x(creative_id=crid, landing_page_url=lp, width=at.get("Width"), height=at.get("Height"))))
            if truncated:
                break
    return S.setup_result("account_id", adv, currency=info.get("CurrencyCode"), labels=SETUP_LABELS,
                          campaigns=list(camps.values()) if "campaign" in lv else [],
                          adsets=list(groups.values()) if "adset" in lv else [], ads=ads, truncated=truncated)


def main() -> None:
    c.run(8000)


if __name__ == "__main__":
    main()
