"""Microsoft Advertising connector (MCP server). Read-only. Bing Ads API v13, REST (JSON) endpoints.

Tools:
- list_accounts: the ad accounts this login can use (Customer Management: GetUser, then SearchAccounts by user),
  each with its parent customer id, currency and time zone
- run_report: start performance reports (Reporting: SubmitGenerateReport, one per customer) and wait for them up
  to `wait_s`; returns the rows, or {status: "running", report_ref} to collect later
- get_report: wait for reports started earlier (PollGenerateReport) and return their rows when done
- get_setup: campaigns, ad groups and ads as they are set up (Campaign Management: GetCampaignsByAccountId,
  GetAdGroupsByCampaignId, GetAdsByAdGroupId), in the shared setup shape (kit/setup.py) for QC

The person's Microsoft token (X-Platform-Token, sent as Authorization: Bearer) and venxr's developer token
(X-Developer-Token) arrive per request. Report files are zipped CSVs on a download host from the allow-list.
Rows use venxr's shared column names (account_id = ad account id, spend in the account's currency).
"""
from __future__ import annotations

import asyncio
import base64
import csv
import io
import json
import os
import random
import re
import zipfile
from datetime import date
from typing import Any
from urllib.parse import urlparse

from kit import ApiError, Connector, Context, ToolError, current
from kit import describe as D
from kit import setup as S

CM = os.getenv("MICROSOFT_ADS_CM_BASE", "https://clientcenter.api.bingads.microsoft.com").rstrip("/")
CAMP = os.getenv("MICROSOFT_ADS_CAMPAIGN_BASE", "https://campaign.api.bingads.microsoft.com").rstrip("/")
REP = os.getenv("MICROSOFT_ADS_REPORTING_BASE", "https://reporting.api.bingads.microsoft.com").rstrip("/")
# Exact hosts, or ".suffix" for a domain and its subdomains. Microsoft says the download domain can change.
REPORT_HOSTS = tuple(h.strip().lower() for h in os.getenv(
    "MICROSOFT_ADS_REPORT_HOSTS", "bingadsappsstorageprod.blob.core.windows.net,.api.bingads.microsoft.com").split(",")
    if h.strip())
POLL_S = float(os.getenv("MICROSOFT_ADS_POLL_S", "5"))
MAX_FILE = int(os.getenv("MICROSOFT_ADS_MAX_FILE", str(200 * 1024 * 1024)))   # unzipped bytes per report
MAX_ACCOUNTS = 50
_ID = re.compile(r"^\d{1,20}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_RID = re.compile(r"^[\x21-\x7e]{1,40}$")               # report request ids: up to 40 characters
_REF = re.compile(r"^msads1\.([A-Za-z0-9_-]{4,6000})$")
AUTH_CODES = {105, 109}                                   # InvalidCredentials, AuthenticationTokenExpired
DENIED_CODES = {106, 2003}                                # UserIsNotAuthorized, ReportingServiceAccountNotAuthorized
RATE_CODE = 117                                           # CallRateExceeded

c = Connector("microsoft_ads", "Microsoft Advertising", account_key="account_id",
              instructions="Read-only access to Microsoft Advertising (Bing Ads): ad accounts and performance "
                           "reports by account, campaign, ad group or ad.")


def _headers(customer_id: str | None = None, account_id: str | None = None) -> dict[str, str]:
    call = current()
    dev = call.header("x-developer-token")
    if not dev:
        raise ToolError("Microsoft Advertising developer token is missing (X-Developer-Token).")
    h = {"Authorization": f"Bearer {call.token}", "DeveloperToken": dev, "Accept": "application/json"}
    if customer_id:
        h["CustomerId"] = customer_id
    if account_id:
        h["CustomerAccountId"] = account_id
    return h


def _fault(body: Any) -> tuple[int, str]:
    """The first error in a REST fault (ApiFaultDetail: OperationErrors / BatchErrors, AdApiFaultDetail: Errors)."""
    if not isinstance(body, dict):
        return 0, ""
    for key in ("OperationErrors", "Errors", "BatchErrors"):
        errs = body.get(key)
        if isinstance(errs, dict):
            errs = [errs]
        for e in errs or []:
            if isinstance(e, dict):
                try:
                    code = int(e.get("Code") or 0)
                except (TypeError, ValueError):
                    code = 0
                name, msg = str(e.get("ErrorCode") or ""), str(e.get("Message") or "").strip()
                return code, f"{name}: {msg}" if name and msg else (msg or name)
    return 0, str(body.get("Message") or body.get("message") or "")


async def _post(url: str, body: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
    """One REST call. 429/5xx are retried by the kit; CallRateExceeded (117) in a fault is retried here."""
    for attempt in range(4):
        r = await c.request("POST", url, headers=headers, json=body, ok=(400, 401, 403, 404))
        try:
            data = r.json() if r.content else {}
        except ValueError:
            raise ApiError("the API sent an answer that isn't JSON", r.status_code) from None
        if r.status_code < 400:
            return data if isinstance(data, dict) else {}
        code, msg = _fault(data)
        if code == RATE_CODE and attempt < 3:
            wait = 2.0 * (attempt + 1) + random.random()      # nosec B311 - jitter, not security
            if wait < current().left() - 2:
                await asyncio.sleep(wait)
                continue
        status = 401 if code in AUTH_CODES or r.status_code == 401 else 403 if code in DENIED_CODES else r.status_code
        if status == 401:
            msg = msg or "the Microsoft login was refused; reconnect Microsoft Advertising"
        raise ApiError(msg or f"HTTP {r.status_code}", status)
    raise ApiError("Microsoft Advertising kept refusing for too many calls; try again in a minute", 429)


# ----------------------------------------------------------------------------- accounts
@c.tool()
async def list_accounts(ctx: Context) -> dict[str, Any]:
    """Every Microsoft Advertising ad account this login can use, with its customer (manager account) id,
    currency, time zone and status."""
    me = await _post(f"{CM}/CustomerManagement/v13/User/Query", {"UserId": None}, _headers())
    uid = str((me.get("User") or {}).get("Id") or "")
    if not _ID.match(uid):
        raise ApiError("Microsoft didn't say who this login is", 502)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    size = 1000                                        # SearchAccounts: up to 1,000 per page
    for page in range(20):
        body = {"Predicates": [{"Field": "UserId", "Operator": "Equals", "Value": uid}],
                "Ordering": [{"Field": "Id", "Order": "Ascending"}], "PageInfo": {"Index": page, "Size": size}}
        res = await _post(f"{CM}/CustomerManagement/v13/Accounts/Search", body, _headers())
        accts = res.get("Accounts") or []
        for a in accts:
            aid = str((a or {}).get("Id") or "")
            if not aid or aid in seen:
                continue
            seen.add(aid)
            out.append({"id": aid, "name": a.get("Name"), "number": a.get("Number"),
                        "currency": a.get("CurrencyCode"), "timezone": a.get("TimeZone"),
                        "status": a.get("AccountLifeCycleStatus"),
                        "customer_id": str(a.get("ParentCustomerId") or "")})
        if len(accts) < size:
            break
    out = c.only_allowed(sorted(out, key=lambda a: (str(a.get("name") or ""), a["id"])))
    return {"accounts": out, "count": len(out)}


# ----------------------------------------------------------------------------- reports
METRICS = ["Impressions", "Clicks", "Spend", "ConversionsQualified", "Revenue"]
LEVELS = {
    "account": ("AccountPerformanceReportRequest", ["AccountId", "AccountName", "CurrencyCode"]),
    "campaign": ("CampaignPerformanceReportRequest", ["AccountId", "AccountName", "CurrencyCode", "CampaignId",
                                                      "CampaignName", "CampaignStatus"]),
    "adset": ("AdGroupPerformanceReportRequest", ["AccountId", "AccountName", "CurrencyCode", "CampaignId",
                                                  "CampaignName", "AdGroupId", "AdGroupName", "Status"]),
    "ad": ("AdPerformanceReportRequest", ["AccountId", "AccountName", "CurrencyCode", "CampaignId", "CampaignName",
                                          "AdGroupId", "AdGroupName", "AdId", "AdTitle", "AdType", "AdStatus"]),
}
# CSV column (as Microsoft writes it) -> shared column name. Anything else becomes snake_case.
COLUMNS = {"AccountId": "account_id", "AccountName": "account_name", "CurrencyCode": "currency",
           "TimePeriod": "date", "CampaignId": "campaign_id", "CampaignName": "campaign_name",
           "CampaignStatus": "campaign_status", "AdGroupId": "adset_id", "AdGroupName": "adset_name",
           "Status": "adset_status", "AdId": "ad_id", "AdTitle": "ad_name", "AdType": "ad_type",
           "AdStatus": "ad_status", "Impressions": "impressions", "Clicks": "clicks", "Spend": "spend",
           "ConversionsQualified": "conversions", "Revenue": "conversion_value"}
_INT = {"impressions", "clicks"}
_FLOAT = {"spend", "conversions", "conversion_value"}


def _snake(h: str) -> str:
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", h).lower()


def _num(v: str) -> float:
    try:
        return float(str(v).replace(",", "").strip() or 0)
    except ValueError:
        return 0.0                                     # "--" and other blanks


def _day(v: str) -> str:
    """TimePeriod of a daily row: 2026-10-01 (format 2.0) or 10/1/2026 (format 1.0)."""
    v = v.strip()
    m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})", v)
    return f"{m.group(3)}-{int(m.group(1)):02d}-{int(m.group(2)):02d}" if m else v[:10]


def parse_csv(text: str) -> list[dict[str, Any]]:
    """Microsoft's CSV: optional "Report Name: ..." header lines and a blank line, the column names, data rows,
    then optionally a "Total" row and a "©2026 Microsoft Corporation. All rights reserved." footer."""
    rows: list[dict[str, Any]] = []
    header: list[str] | None = None
    for rec in csv.reader(io.StringIO(text)):
        if not rec or not any(x.strip() for x in rec):
            continue
        first = rec[0].strip()
        if header is None:
            if first == "AccountId" or "AccountId" in [x.strip() for x in rec]:
                header = [COLUMNS.get(h.strip(), _snake(h.strip())) for h in rec]
            continue                                   # report header lines before the column names
        if first.startswith(("Total", "©", "@")) or "Microsoft Corporation" in first:
            continue                                   # totals and the footer
        row: dict[str, Any] = {}
        for name, v in zip(header, rec):
            if name in _INT:
                row[name] = int(_num(v))
            elif name in _FLOAT:
                row[name] = round(_num(v), 2)
            elif name == "date":
                row[name] = _day(v)
            else:
                row[name] = v.strip()
        if row.get("account_id"):
            rows.append(row)
    return rows


def _ymd(d: str) -> dict[str, int]:
    x = date.fromisoformat(d)
    return {"Day": x.day, "Month": x.month, "Year": x.year}


def _accounts(accounts: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The accounts as list_accounts gave them, checked against the allow-list; by id."""
    out: dict[str, dict[str, Any]] = {}
    for a in accounts or []:
        if not isinstance(a, dict):
            raise ToolError("accounts must be the account objects list_accounts returned.")
        aid = c.allow(a.get("id"))
        cid = str(a.get("customer_id") or "").strip()
        if not _ID.match(aid) or not _ID.match(cid):
            raise ToolError("Each account needs its numeric id and customer_id (as list_accounts returned them).")
        out[aid] = {**a, "id": aid, "customer_id": cid}
    if not out:
        raise ToolError("Which accounts? Pass accounts from list_accounts.")
    if len(out) > MAX_ACCOUNTS:
        raise ToolError(f"Up to {MAX_ACCOUNTS} accounts per report.")
    return out


def _ref(jobs: list[list[str]]) -> str:
    raw = json.dumps(jobs, separators=(",", ":")).encode()
    return "msads1." + base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _unref(ref: str) -> list[list[str]]:
    m = _REF.match(str(ref or ""))
    try:
        if not m:
            raise ValueError
        s = m.group(1)
        jobs = json.loads(base64.urlsafe_b64decode(s + "=" * (-len(s) % 4)))
        if not isinstance(jobs, list) or not 0 < len(jobs) <= MAX_ACCOUNTS:
            raise ValueError
        for j in jobs:
            if (not isinstance(j, list) or len(j) != 4 or not all(isinstance(x, str) for x in j)
                    or not _ID.match(j[0]) or not _ID.match(j[1]) or not _RID.match(j[2]) or j[3] not in LEVELS):
                raise ValueError
    except ValueError:
        raise ToolError("report_ref isn't one this connector gave out.") from None
    return jobs


def _host_ok(url: str) -> bool:
    u = urlparse(url)
    host = (u.hostname or "").lower()
    listed = any(host == h or (h.startswith(".") and host.endswith(h)) for h in REPORT_HOSTS)
    if u.scheme == "https":
        return listed
    return u.scheme == "http" and listed and host in ("127.0.0.1", "localhost")    # local tests only


async def _download(url: str) -> list[dict[str, Any]]:
    if not _host_ok(url):
        raise ToolError("Microsoft sent a report link venxr doesn't download from.")
    r = await c.request("GET", url)                     # a signed link: no credentials are sent
    try:
        with zipfile.ZipFile(io.BytesIO(r.content)) as z:
            files = [i for i in z.infolist() if not i.is_dir()]
            if sum(i.file_size for i in files) > MAX_FILE:
                raise ToolError("This report is too large; ask for fewer accounts or a shorter date range.")
            text = "\n".join(z.read(i).decode("utf-8-sig", errors="replace") for i in files)
    except zipfile.BadZipFile:
        text = r.content.decode("utf-8-sig", errors="replace")   # not zipped: read it as it is
    return parse_csv(text)


def _finish(rows: list[dict[str, Any]], accts: dict[str, dict[str, Any]], level: str) -> list[dict[str, Any]]:
    stray = {str(r.get("account_id")) for r in rows} - set(accts)
    if stray:
        raise ToolError("The report included accounts that weren't asked for.")
    for r in rows:
        a = accts[str(r["account_id"])]
        r["account_name"] = r.get("account_name") or a.get("name")
        r["currency"] = r.get("currency") or a.get("currency")
        if level == "ad" and not r.get("ad_name"):
            r["ad_name"] = f"{r.get('ad_type') or 'Ad'} {r.get('ad_id')}".strip()
    return rows


async def _wait(jobs: list[list[str]], accts: dict[str, dict[str, Any]], wait_s: float) -> dict[str, Any]:
    ref = _ref(jobs)
    end = min(current().left() - 10, max(0.0, wait_s))
    t0 = asyncio.get_running_loop().time()
    while True:
        urls: list[str] = []
        pending = 0
        for cid, aid, rid, _ in jobs:
            res = await _post(f"{REP}/Reporting/v13/GenerateReport/Poll", {"ReportRequestId": rid},
                              _headers(cid, aid))
            st = res.get("ReportRequestStatus") or {}
            state = str(st.get("Status") or "")
            if state == "Error":
                raise ToolError("Microsoft Advertising couldn't build this report. Try again, or ask for fewer "
                                "accounts or a shorter date range.")
            if state == "Success":
                if st.get("ReportDownloadUrl"):         # no link: no data for these accounts and dates
                    urls.append(str(st["ReportDownloadUrl"]))
            else:
                pending += 1
        if not pending:
            rows: list[dict[str, Any]] = []
            for u in urls:
                rows += await _download(u)
            rows = _finish(rows, accts, jobs[0][3])
            cur = sorted({str(r.get("currency")) for r in rows if r.get("currency")})
            if not rows:
                cur = sorted({str(a.get("currency")) for a in accts.values() if a.get("currency")})
            return c.rows_out(rows, status="done", report_ref=ref, level=jobs[0][3],
                              currency=cur[0] if len(cur) == 1 else None)
        if asyncio.get_running_loop().time() - t0 + POLL_S > end:
            return {"status": "running", "report_ref": ref, "pending": pending,
                    "note": "Microsoft Advertising is still building this report. Collect it later with "
                            "get_report(report_ref)."}
        await asyncio.sleep(POLL_S)


@c.tool(deadline_arg="deadline")
async def run_report(ctx: Context, accounts: list[dict[str, Any]], start_date: str, end_date: str,
                     level: str = "campaign", by_day: bool = False, wait_s: float = 40,
                     deadline: float | None = None) -> dict[str, Any]:
    """Start a Microsoft Advertising performance report for these accounts (as list_accounts returned them) and
    wait up to wait_s. level: account, campaign, adset (ad group) or ad. Returns rows in venxr's shared names
    (spend in the account's currency, conversions, conversion_value = revenue), or {status: running, report_ref}."""
    accts = _accounts(accounts)
    if level not in LEVELS:
        raise ToolError("level must be account, campaign, adset (ad group) or ad.")
    for d in (start_date, end_date):
        if not _DATE.match(str(d)):
            raise ToolError(f"'{d}' isn't a YYYY-MM-DD date.")
    try:
        if date.fromisoformat(end_date) < date.fromisoformat(start_date):
            raise ToolError("end_date is before start_date.")
    except ValueError:
        raise ToolError("Those aren't real dates.") from None
    rtype, attrs = LEVELS[level]
    columns = attrs + (["TimePeriod"] if by_day else []) + METRICS
    groups: dict[str, list[str]] = {}
    for aid, a in accts.items():
        groups.setdefault(a["customer_id"], []).append(aid)
    jobs: list[list[str]] = []
    for cid, ids in sorted(groups.items()):
        body = {"ReportRequest": {
            "Type": rtype, "ReportName": f"venxr {level} {start_date}..{end_date}", "Format": "Csv",
            "FormatVersion": "2.0", "ExcludeReportHeader": True, "ExcludeReportFooter": True,
            "ExcludeColumnHeaders": False, "ReturnOnlyCompleteData": False,
            "Aggregation": "Daily" if by_day else "Summary", "Columns": columns,
            "Scope": {"AccountIds": ids},
            "Time": {"CustomDateRangeStart": _ymd(start_date), "CustomDateRangeEnd": _ymd(end_date)}}}
        res = await _post(f"{REP}/Reporting/v13/GenerateReport/Submit", body, _headers(cid, ids[0]))
        rid = str(res.get("ReportRequestId") or "")
        if not _RID.match(rid):
            raise ToolError("Microsoft Advertising didn't start the report.")
        jobs.append([cid, ids[0], rid, level])
    return await _wait(jobs, accts, wait_s)


@c.tool(deadline_arg="deadline")
async def get_report(ctx: Context, report_ref: str, accounts: list[dict[str, Any]], wait_s: float = 40,
                     deadline: float | None = None) -> dict[str, Any]:
    """Wait for a report started with run_report (its report_ref and the same accounts) and return its rows."""
    jobs = _unref(report_ref)
    accts = _accounts(accounts)
    for cid, aid, _, _ in jobs:
        if aid not in accts or accts[aid]["customer_id"] != cid:
            raise ToolError("Pass the accounts the report was started for.")
    return await _wait(jobs, accts, wait_s)


# ----------------------------------------------------------------------------- setup for QC (kit/setup.py)
LABELS = {"campaign": "Campaign", "adset": "Ad group", "ad": "Ad"}
# configured status in shared words; the platform's own word goes to delivery
M_STATUS = {"BUDGETPAUSED": "ACTIVE", "BUDGETANDMANUALPAUSED": "PAUSED", "EXPIRED": "ACTIVE", "INACTIVE": "PAUSED"}
M_REVIEW = {"ACTIVE": "APPROVED", "ACTIVELIMITED": "LIMITED", "DISAPPROVED": "REJECTED", "INACTIVE": "PENDING"}
CAMPAIGN_TYPES = "Search Shopping DynamicSearchAds Audience PerformanceMax"
AD_TYPES = ["AppInstall", "DynamicSearch", "ExpandedText", "Product", "ResponsiveAd", "ResponsiveSearch", "Text"]


def _upper(v: Any) -> str | None:
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", str(v)).upper() if v else None


def _date(d: Any) -> str | None:
    if not isinstance(d, dict) or not d.get("Year"):
        return None
    return f"{int(d['Year']):04d}-{int(d.get('Month') or 1):02d}-{int(d.get('Day') or 1):02d}"


def _amount(v: Any) -> float | None:
    v = v.get("Amount") if isinstance(v, dict) else v
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _assets(links: Any) -> list[str]:
    return [str((x.get("Asset") or {}).get("Text")) for x in links or []
            if isinstance(x, dict) and (x.get("Asset") or {}).get("Text")]


def _params(v: Any) -> list[str]:
    return [f"{{_{p.get('Key')}}}={p.get('Value')}" for p in (v or {}).get("Parameters") or [] if p.get("Key")]


def _ids_arg(vals: list[str] | None, what: str) -> set[str]:
    out = {str(v).strip() for v in vals or []}
    if any(not _ID.match(v) for v in out):
        raise ToolError(f"{what}: numeric ids only.")
    return out


def _x(**kw: Any) -> dict[str, Any]:
    return {k: v for k, v in kw.items() if v not in (None, "", [])}


GROUP_FIELDS = "AdGroupType,CpmBid,FrequencyCapSettings"     # additional fields of an ad group (v13): not sent unless asked for


def _ad_name(a: dict[str, Any]) -> str:
    """Microsoft ads have no name: their first title or headline, else their type and id."""
    heads = a.get("Headlines") or []
    heads = heads.get("AssetLink") or [] if isinstance(heads, dict) else heads      # the API's wrapper, or a plain list
    one = heads[0] if heads and isinstance(heads[0], dict) else {}
    first = (one.get("Asset") or {}).get("Text") or one.get("Text")
    return str(a.get("Name") or a.get("TitlePart1") or a.get("Title") or first or f"{a.get('Type') or 'Ad'} {a.get('Id')}")


@c.tool()
async def list_objects(ctx: Context, account_id: str, customer_id: str, level: str, parent_id: str | None = None,
                       search: str | None = None, statuses: list[str] | None = None, after: str | None = None,
                       limit: int = 200) -> dict[str, Any]:
    """One level of an account, a page at a time: campaigns, ad groups (level adset; parent_id: a campaign) or ads
    (level ad; parent_id: an ad group, which ads need). Each item: id, name, status (Microsoft's own word in capitals:
    ACTIVE, PAUSED, BUDGETPAUSED, EXPIRED, ...) and parent_id. search: part of a name. statuses keeps only those.
    customer_id is the account's customer (as list_accounts gave it). Pass next_after back as after."""
    aid = c.allow(account_id)
    cid = str(customer_id or "").strip()
    if not _ID.match(aid) or not _ID.match(cid):
        raise ToolError("account_id and customer_id are numeric (as list_accounts gave them).")
    if level not in ("campaign", "adset", "ad"):
        raise ToolError("level must be campaign, adset (ad group) or ad.")
    if parent_id is not None and (level == "campaign" or not _ID.match(str(parent_id))):
        raise ToolError("parent_id is the numeric id of the level above (none for campaigns).")
    if level == "ad" and not parent_id:
        raise ToolError("Ads are listed per ad group: give parent_id.")
    h = _headers(cid, aid)
    if level == "campaign":
        got = (await _post(f"{CAMP}/CampaignManagement/v13/Campaigns/QueryByAccountId",
                           {"AccountId": aid, "CampaignType": CAMPAIGN_TYPES}, h)).get("Campaigns") or []
        rows = [(x, None) for x in got if x]
    elif level == "adset":
        camps = [str(parent_id)] if parent_id else [str(x.get("Id")) for x in (await _post(
            f"{CAMP}/CampaignManagement/v13/Campaigns/QueryByAccountId",
            {"AccountId": aid, "CampaignType": CAMPAIGN_TYPES}, h)).get("Campaigns") or [] if x]
        gate = asyncio.Semaphore(5)

        async def groups(k: str) -> dict[str, Any]:
            async with gate:
                return await _post(f"{CAMP}/CampaignManagement/v13/AdGroups/QueryByCampaignId", {"CampaignId": k}, h)
        per = await asyncio.gather(*(groups(k) for k in camps))
        rows = [(g, k) for k, res in zip(camps, per) for g in res.get("AdGroups") or [] if g]
    else:
        got = (await _post(f"{CAMP}/CampaignManagement/v13/Ads/QueryByAdGroupId",
                           {"AdGroupId": str(parent_id), "AdTypes": AD_TYPES}, h)).get("Ads") or []
        rows = [(x, str(parent_id)) for x in got if x]
    want = {str(v).upper() for v in statuses or []}
    text = (search or "").strip().lower()
    items = [{"id": str(x.get("Id")), "name": name, "status": str(x.get("Status") or "").upper(), "parent_id": par}
             for x, par in rows
             if (name := (_ad_name(x) if level == "ad" else str(x.get("Name") or "")))
             and (not want or str(x.get("Status") or "").upper() in want) and (not text or text in name.lower())]
    start = int(after) if str(after or "").isdigit() else 0
    n = max(1, min(int(limit), 1000))
    more = start + n < len(items)
    return {"account_id": aid, "level": level, "items": items[start:start + n],
            "next_after": str(start + n) if more else None}


# What Microsoft Advertising is for venxr (kit/describe.py): its levels, money unit and how list_objects lists them.
D.register(c, D.describe_answer(
    label="Microsoft Advertising", color="#00809d", money="major",
    paging={"cursor_out": "next_after", "cursor_in": "after"},
    levels=[{"key": "campaign", "label": "Campaign", "parent": None},
            {"key": "adset", "label": "Ad group", "parent": "campaign", "parent_field": "parent_id"},
            {"key": "ad", "label": "Ad", "parent": "adset", "parent_field": "parent_id"}],
    list_tool="list_objects",
    inputs={"account": "account_id", "level": "level", "parent": "parent_id", "search": "search",
            "statuses": "statuses", "cursor": "after"},
    items="items", status="status", active=["ACTIVE"]))


@c.tool(deadline_arg="deadline")
async def get_setup(ctx: Context, account_id: str, customer_id: str, levels: list[str] | None = None,
                    campaign_ids: list[str] | None = None, adset_ids: list[str] | None = None,
                    ad_ids: list[str] | None = None, statuses: list[str] | None = None, max_ads: int = 5000,
                    deadline: float | None = None) -> dict[str, Any]:
    """Campaigns, ad groups (level adset) and ads as they are set up: status, campaign type, bidding, budgets,
    dates, languages, final URLs with their final URL suffix, tracking template and custom parameters, ad text and
    editorial status. customer_id is the account's customer (as list_accounts gave it). The shared setup shape
    (kit/setup.py), for quality checks."""
    aid = c.allow(account_id)
    cid = str(customer_id or "").strip()
    if not _ID.match(aid) or not _ID.match(cid):
        raise ToolError("account_id and customer_id are numeric (as list_accounts gave them).")
    lv, want = S.levels_arg(levels), S.statuses_arg(statuses)
    ids = {k: _ids_arg(v, k) for k, v in (("campaign_ids", campaign_ids), ("adset_ids", adset_ids),
                                          ("ad_ids", ad_ids))}
    h = _headers(cid, aid)
    acct = (await _post(f"{CM}/CustomerManagement/v13/Account/Query", {"AccountId": aid}, h)).get("Account") or {}
    body: dict[str, Any] = {"AccountId": aid, "CampaignType": CAMPAIGN_TYPES}
    if ids["campaign_ids"]:
        body["CampaignIds"] = sorted(ids["campaign_ids"])
    path = "Campaigns/QueryByIds" if ids["campaign_ids"] else "Campaigns/QueryByAccountId"
    camps: dict[str, dict[str, Any]] = {}
    raw_c: dict[str, dict[str, Any]] = {}
    for cp in (await _post(f"{CAMP}/CampaignManagement/v13/{path}", body, h)).get("Campaigns") or []:
        if not cp:
            continue                                   # QueryByIds answers null for an id it doesn't know
        st = S.shared_status(cp.get("Status"), M_STATUS)
        if not S.keep(st, want):
            continue
        raw_c[str(cp.get("Id"))] = cp
        budget = _amount(cp.get("DailyBudget"))
        camps[str(cp.get("Id"))] = S.obj(
            "campaign", id=cp.get("Id"), name=cp.get("Name"), status=st, delivery=_upper(cp.get("Status")),
            objective=cp.get("CampaignType"), bid_strategy=(cp.get("BiddingScheme") or {}).get("Type"),
            daily_budget=budget, start=_date(cp.get("StartDate")), end=_date(cp.get("EndDate")),
            extra=_x(campaign_type=cp.get("CampaignType"), budget_pacing=cp.get("BudgetType"),
                     shared_budget=bool(cp.get("BudgetId")), tracking_template=cp.get("TrackingUrlTemplate"),
                     final_url_suffix=cp.get("FinalUrlSuffix"), custom_parameters=_params(cp.get("UrlCustomParameters")),
                     languages=list(cp.get("Languages") or []) or None))
    groups: dict[str, dict[str, Any]] = {}
    raw_g: dict[str, dict[str, Any]] = {}
    if "adset" in lv or "ad" in lv:
        with_groups = [(i, cp) for i, cp in raw_c.items() if str(cp.get("CampaignType") or "") != "PerformanceMax"]    # PerformanceMax has asset groups, not ad groups
        pmax = len(raw_c) - len(with_groups)
        if pmax:
            current().notes.append(f"{pmax} Performance Max campaign{'' if pmax == 1 else 's'}: their asset groups and ads aren't read, "
                                   "so ad group and ad rules don't cover them.")

        async def groups_of(it: tuple[str, dict[str, Any]]) -> dict[str, Any]:
            """An ad group's frequency cap, type and CPM bid come back only when asked for; a version that refuses them still reads the rest."""
            url = f"{CAMP}/CampaignManagement/v13/AdGroups/QueryByCampaignId"
            try:
                return await _post(url, {"CampaignId": it[0], "ReturnAdditionalFields": GROUP_FIELDS}, h)
            except ApiError:
                return await _post(url, {"CampaignId": it[0]}, h)
        group_reads = await S.bounded(with_groups, groups_of, 5)
        for (camp_id, cp), res in zip(with_groups, group_reads):
            for ag in res.get("AdGroups") or []:
                gid = str(ag.get("Id"))
                st = S.shared_status(ag.get("Status"), M_STATUS)
                if (ids["adset_ids"] and gid not in ids["adset_ids"]) or not S.keep(st, want):
                    continue
                raw_g[gid] = {**ag, "_campaign": camp_id}
                scheme = (ag.get("BiddingScheme") or {}).get("Type")
                freq = ag.get("FrequencyCapSettings")
                groups[gid] = S.obj(
                    "adset", id=gid, name=ag.get("Name"), campaign_id=camp_id, status=st,
                    delivery=_upper(ag.get("Status")), objective=camps[camp_id].get("objective"),
                    bid_strategy=camps[camp_id].get("bid_strategy") if scheme in (None, "InheritFromParent") else scheme,
                    bid_amount=_amount(ag.get("CpcBid")) or _amount(ag.get("CpmBid")),
                    start=_date(ag.get("StartDate")), end=_date(ag.get("EndDate")),
                    languages=cp.get("Languages") or ([ag["Language"]] if ag.get("Language") else None),
                    placements=[ag["Network"]] if ag.get("Network") else None,
                    frequency_cap=bool(freq) if freq is not None else None,
                    extra=_x(ad_group_type=ag.get("AdGroupType"), network=ag.get("Network"),
                             tracking_template=ag.get("TrackingUrlTemplate"), final_url_suffix=ag.get("FinalUrlSuffix"),
                             custom_parameters=_params(ag.get("UrlCustomParameters"))))
    ads: list[dict[str, Any]] = []
    cap = max(1, min(int(max_ads or 5000), 50000))
    truncated = False
    if "ad" in lv:
        ad_reads = await S.bounded(list(raw_g), lambda gid: _post(
            f"{CAMP}/CampaignManagement/v13/Ads/QueryByAdGroupId", {"AdGroupId": gid, "AdTypes": AD_TYPES}, h), 5)
        for (gid, ag), res in zip(raw_g.items(), ad_reads):
            if truncated:
                break
            cp = raw_c[ag["_campaign"]]
            for ad in res.get("Ads") or []:
                st = S.shared_status(ad.get("Status"), M_STATUS)
                if (ids["ad_ids"] and str(ad.get("Id")) not in ids["ad_ids"]) or not S.keep(st, want):
                    continue
                if len(ads) >= cap:
                    truncated = True
                    break
                heads = _assets(ad.get("Headlines")) or [x for x in (ad.get("TitlePart1"), ad.get("TitlePart2"),
                                                                     ad.get("TitlePart3")) if x]
                descs = _assets(ad.get("Descriptions")) or [x for x in (ad.get("Text"), ad.get("TextPart2")) if x]
                long_head = ad.get("LongHeadlineString") or (_assets(ad.get("LongHeadlines")) or [None])[0]
                urls = ad.get("FinalUrls") or []
                pp = [x for x in (ad.get("Path1"), ad.get("Path2")) if x]
                ads.append(S.obj(
                    "ad", id=ad.get("Id"), campaign_id=ag["_campaign"], adset_id=gid, status=st,
                    delivery=_upper(ad.get("Status")), review_status=M_REVIEW.get(str(ad.get("EditorialStatus") or "").upper()),
                    format=_upper(ad.get("Type")).lower() if ad.get("Type") else None,
                    headline=(heads or [ad.get("Headline") or ad.get("Title") or long_head])[0],
                    body=(descs or [None])[0], cta=ad.get("CallToAction"), link_url=(urls or [None])[0],
                    url_parameters=ad.get("FinalUrlSuffix") or ag.get("FinalUrlSuffix") or cp.get("FinalUrlSuffix"),
                    tracking_template=ad.get("TrackingUrlTemplate") or ag.get("TrackingUrlTemplate")
                    or cp.get("TrackingUrlTemplate"),
                    display_url="/".join(x for x in [ad.get("Domain") or ad.get("DisplayUrl"), *pp] if x) or None,
                    extra=_x(ad_type=ad.get("Type"), editorial_status=ad.get("EditorialStatus"), headlines=heads,
                             descriptions=descs, final_urls=urls, final_mobile_urls=ad.get("FinalMobileUrls"),
                             custom_parameters=_params(ad.get("UrlCustomParameters")) or _params(
                                 ag.get("UrlCustomParameters")) or _params(cp.get("UrlCustomParameters")))))
    return S.setup_result("account_id", aid, currency=acct.get("CurrencyCode"), labels=LABELS,
                          campaigns=list(camps.values()) if "campaign" in lv else [],
                          adsets=list(groups.values()) if "adset" in lv else [], ads=ads, truncated=truncated)


def main() -> None:
    c.run(8000)


if __name__ == "__main__":
    main()
