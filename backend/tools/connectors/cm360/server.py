"""Campaign Manager 360 connector (MCP server). Read-only.

Tools:
- list_accounts: the CM360 advertisers this login can report on, across its user profiles (Campaign Manager 360
  API: userProfiles.list, then dimensionValues.query for the advertiser dimension)
- run_report: start an offline STANDARD report for these advertisers (reports.insert + reports.run) and wait for
  it up to `wait_s`; returns the rows, or {status: "running", report_ref} to collect later
- get_report: wait for a report started earlier (report_ref) and return its rows when it's done
- get_setup: campaigns, placements and ads as they are set up (trafficking API), in the shared setup shape
  (kit/setup.py) for QC

A report runs inside one user profile, so advertisers from several CM360 accounts start one report per profile.
The one-time reports are deleted once their files are downloaded. Rows use venxr's shared column names
(account_id = advertiser id, campaign, adset = placement, ad = ad; spend = media cost).
"""
from __future__ import annotations

import asyncio
import csv
import io
import os
import re
from datetime import date, timedelta
from typing import Any
from urllib.parse import urljoin, urlparse

from kit import ApiError, Connector, Context, ToolError, current
from kit import describe as D
from kit import setup as S

BASE = os.getenv("CM360_BASE", "https://dfareporting.googleapis.com").rstrip("/")
VERSION = os.getenv("CM360_API_VERSION", "v5")
REPORT_HOSTS = {h.strip() for h in os.getenv(
    "CM360_REPORT_HOSTS", "dfareporting.googleapis.com,www.googleapis.com,storage.googleapis.com").split(",")
    if h.strip()}
POLL_S = float(os.getenv("CM360_POLL_S", "5"))
LIST_DAYS = int(os.getenv("CM360_LIST_DAYS", "365"))     # advertisers with a value in this window are listed
MAX_ACCOUNTS = 50
_ID = re.compile(r"^\d{1,20}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_PART = r"\d{1,20}:\d{1,20}:\d{1,20}"
_REF = re.compile(rf"^(account|campaign|adset|ad)\.([01])/({_PART}(?:;{_PART}){{0,{MAX_ACCOUNTS - 1}}})$")

c = Connector("cm360", "Campaign Manager 360", account_key="account_id",
              instructions="Read-only access to Campaign Manager 360: advertisers and offline delivery reports.")

# venxr level -> CM360 dimensions (id and name pairs, in the order they appear in the file)
LEVELS = {
    "account": ["advertiserId", "advertiser"],
    "campaign": ["advertiserId", "advertiser", "campaignId", "campaign"],
    "adset": ["advertiserId", "advertiser", "campaignId", "campaign", "placementId", "placement"],
    "ad": ["advertiserId", "advertiser", "campaignId", "campaign", "placementId", "placement", "adId", "ad"],
}
METRICS = ["impressions", "clicks", "mediaCost", "activityClickThroughConversions", "activityViewThroughConversions",
           "activityClickThroughRevenue", "activityViewThroughRevenue"]
NAMES = {"advertiserId": "account_id", "advertiser": "account_name", "campaignId": "campaign_id",
         "campaign": "campaign_name", "placementId": "adset_id", "placement": "adset_name", "adId": "ad_id",
         "ad": "ad_name", "date": "date", "impressions": "impressions", "clicks": "clicks", "mediaCost": "spend",
         "activityClickThroughConversions": "click_through_conversions",
         "activityViewThroughConversions": "view_through_conversions",
         "activityClickThroughRevenue": "click_through_revenue",
         "activityViewThroughRevenue": "view_through_revenue"}
_INT = {"impressions", "clicks"}
_TEXT = {"account_id", "account_name", "campaign_id", "campaign_name", "adset_id", "adset_name", "ad_id", "ad_name",
         "date"}
# Account.currencyId and Account.reportGenerationTimeZoneId, as the Campaign Manager 360 API documents them
CURRENCIES = {1: "USD", 2: "GBP", 3: "ESP", 4: "SEK", 5: "CAD", 6: "JPY", 7: "DEM", 8: "AUD", 9: "FRF", 10: "ITL",
              11: "DKK", 12: "NOK", 13: "FIM", 14: "ZAR", 15: "IEP", 16: "NLG", 17: "EUR", 18: "KRW", 19: "TWD",
              20: "SGD", 21: "CNY", 22: "HKD", 23: "NZD", 24: "MYR", 25: "BRL", 26: "PTE", 28: "CLP", 29: "TRY",
              30: "ARS", 31: "PEN", 32: "ILS", 33: "CHF", 34: "VEF", 35: "COP", 36: "GTQ", 37: "PLN", 39: "INR",
              40: "THB", 41: "IDR", 42: "CZK", 43: "RON", 44: "HUF", 45: "RUB", 46: "AED", 47: "BGN", 48: "HRK",
              49: "MXN", 50: "NGN", 51: "EGP"}
TIMEZONES = {1: "America/New_York", 2: "Europe/London", 3: "Europe/Paris", 4: "Africa/Johannesburg",
             5: "Asia/Jerusalem", 6: "Asia/Shanghai", 7: "Asia/Hong_Kong", 8: "Asia/Tokyo", 9: "Australia/Sydney",
             10: "Asia/Dubai", 11: "America/Los_Angeles", 12: "Pacific/Auckland", 13: "America/Sao_Paulo",
             16: "America/Asuncion", 17: "America/Chicago", 18: "America/Denver", 19: "America/St_Johns",
             20: "Asia/Dhaka", 21: "Asia/Jakarta", 22: "Asia/Kabul", 23: "Asia/Karachi", 24: "Asia/Calcutta",
             25: "Asia/Pyongyang", 26: "Asia/Rangoon", 27: "Atlantic/Cape_Verde", 28: "Atlantic/South_Georgia",
             29: "Australia/Adelaide", 30: "Australia/Lord_Howe", 31: "Europe/Moscow", 32: "Pacific/Kiritimati",
             35: "Pacific/Norfolk", 36: "Pacific/Tongatapu"}


def _url(path: str) -> str:
    return f"{BASE}/dfareporting/{VERSION}/{path.lstrip('/')}"


def _auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {current().token}"}


def _int(v: Any) -> int | None:
    try:
        return int(str(v))
    except (TypeError, ValueError):
        return None


# ----------------------------------------------------------------------------- accounts (= advertisers)
async def _account_info(profile: str, account: str) -> tuple[str | None, str | None]:
    """The CM360 account's currency and report time zone. accounts.get needs the dfatrafficking scope; without it
    both stay unknown and the listing says so."""
    try:
        a = await c.json("GET", _url(f"userprofiles/{profile}/accounts/{account}"), headers=_auth(), retries=1)
    except ApiError as e:
        if e.status == 401:
            raise
        current().notes.append(f"Currency of CM360 account {account} is unknown ({e}).")
        return None, None
    return CURRENCIES.get(_int(a.get("currencyId")) or 0), TIMEZONES.get(_int(a.get("reportGenerationTimeZoneId")) or 0)


async def _advertisers(profile: str) -> list[dict[str, Any]]:
    today = date.today()
    body = {"kind": "dfareporting#dimensionValueRequest", "dimensionName": "advertiser",
            "startDate": (today - timedelta(days=LIST_DAYS)).isoformat(), "endDate": today.isoformat()}
    out: list[dict[str, Any]] = []
    tok = None
    for _ in range(50):
        page = await c.json("POST", _url(f"userprofiles/{profile}/dimensionvalues/query"), headers=_auth(),
                            params={"maxResults": 100, **({"pageToken": tok} if tok else {})}, json=body)
        out += page.get("items") or []
        tok = page.get("nextPageToken")
        if not tok or not page.get("items"):
            break
    return out


@c.tool()
async def list_accounts(ctx: Context) -> dict[str, Any]:
    """Every CM360 advertiser this login can report on, with the user profile and CM360 account it belongs to."""
    profiles = (await c.json("GET", _url("userprofiles"), headers=_auth())).get("items") or []
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    sem = asyncio.Semaphore(4)

    async def per_profile(p: dict[str, Any]) -> list[dict[str, Any]]:
        pid, acc = str(p.get("profileId") or ""), str(p.get("accountId") or "")
        if not (_ID.match(pid) and _ID.match(acc)):
            return []
        async with sem:
            try:
                advs = await _advertisers(pid)
            except ApiError as e:
                if e.status == 401:
                    raise
                current().notes.append(f"Profile {p.get('accountName') or pid}: {e}")
                return []
            cur, tz = await _account_info(pid, acc) if advs else (None, None)
        return [{"id": str(a.get("id") or ""), "name": a.get("value"), "currency": cur, "timezone": tz,
                 "status": None, "profile_id": pid, "cm_account_id": acc, "cm_account_name": p.get("accountName"),
                 "subaccount_id": str(p.get("subAccountId") or "") or None} for a in advs]

    for rows in await asyncio.gather(*(per_profile(p) for p in profiles[:50])):
        for a in rows:
            if _ID.match(a["id"]) and a["id"] not in seen:
                seen.add(a["id"])
                out.append(a)
    out = c.only_allowed(sorted(out, key=lambda a: (str(a.get("cm_account_name")), str(a.get("name")))))
    return {"accounts": out, "count": len(out)}


# ----------------------------------------------------------------------------- reports
def _accounts(accounts: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The accounts as list_accounts gave them, checked and keyed by advertiser id."""
    out: dict[str, dict[str, Any]] = {}
    for a in accounts or []:
        if not isinstance(a, dict):
            raise ToolError("Pass the accounts as list_accounts returned them.")
        aid = c.allow(a.get("id"))
        pid, acc = str(a.get("profile_id") or ""), str(a.get("cm_account_id") or "")
        if not (_ID.match(aid) and _ID.match(pid) and _ID.match(acc)):
            raise ToolError(f"Account {aid} needs a numeric id, profile_id and cm_account_id, as list_accounts "
                            "returned them.")
        out[aid] = {**a, "id": aid, "profile_id": pid, "cm_account_id": acc}
    if not out:
        raise ToolError("Which accounts? Pass accounts from list_accounts.")
    if len(out) > MAX_ACCOUNTS:
        raise ToolError(f"Up to {MAX_ACCOUNTS} accounts per report.")
    return out


def _val(name: str, v: str) -> Any:
    v = (v or "").strip()
    if name == "date":
        return v.replace("/", "-")
    if name in _TEXT:
        return v
    try:
        f = float(v.replace(",", ""))
    except ValueError:
        return 0 if name in _INT else 0.0
    return int(f) if name in _INT else round(f, 4)


def parse_csv(text: str, fields: list[str]) -> list[dict[str, Any]]:
    """A CM360 CSV file: a block about the report, a "Report Fields" line, the header row, data rows, then a
    "Grand Total:" row. Columns come in the order the report asked for them."""
    recs = list(csv.reader(io.StringIO(text)))
    start = next((i + 1 for i, r in enumerate(recs) if [x.strip() for x in r if x.strip()] == ["Report Fields"]), 0)
    if start >= len(recs) or len(recs[start]) != len(fields):
        raise ToolError("CM360 sent a report file venxr can't read.")
    names = [NAMES[f] for f in fields]
    rows: list[dict[str, Any]] = []
    for rec in recs[start + 1:]:
        if not rec or not any(x.strip() for x in rec) or rec[0].strip().lower().startswith("grand total"):
            break
        rows.append({n: _val(n, v) for n, v in zip(names, rec)})
    return rows


def _shape(row: dict[str, Any], acct: dict[str, Any]) -> dict[str, Any]:
    out = {"account_id": row["account_id"], "account_name": row.get("account_name") or acct.get("name"),
           "currency": acct.get("currency")}
    for k, v in row.items():
        if k not in out:
            out[k] = v
    out["conversions"] = round(row.get("click_through_conversions", 0.0) + row.get("view_through_conversions", 0.0), 4)
    out["conversion_value"] = round(row.get("click_through_revenue", 0.0) + row.get("view_through_revenue", 0.0), 4)
    return out


async def _download(url: str) -> str:
    """The file from its apiUrl. Google answers with a redirect; only allow-listed hosts are followed, and the
    token goes only to Google API hosts."""
    for _ in range(4):
        u = urlparse(url)
        local = u.hostname in ("127.0.0.1", "localhost")
        if u.hostname not in REPORT_HOSTS or (u.scheme != "https" and not (u.scheme == "http" and local)):
            raise ToolError(f"CM360 sent a report link to {u.hostname}, which venxr doesn't download from.")
        google = bool(u.hostname and u.hostname.endswith(".googleapis.com")) or (local and "/dfareporting/" in u.path)
        r = await c.request("GET", url, headers=_auth() if google else {})
        if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
            url = urljoin(url, r.headers["location"])
            continue
        return r.content.decode("utf-8-sig", errors="replace")
    raise ToolError("CM360 redirected the report download too many times.")


async def _delete(profile: str, report: str) -> None:
    try:
        await c.request("DELETE", _url(f"userprofiles/{profile}/reports/{report}"), headers=_auth(), retries=0)
    except (ApiError, TimeoutError):
        pass                                        # a leftover one-time report is harmless


def _fields(level: str, by_day: bool) -> list[str]:
    return LEVELS[level] + (["date"] if by_day else []) + METRICS


async def _wait(parts: list[tuple[str, str, str]], level: str, by_day: bool, wait_s: float,
                accts: dict[str, dict[str, Any]]) -> dict[str, Any]:
    ref = f"{level}.{int(by_day)}/" + ";".join(":".join(p) for p in parts)
    fields = _fields(level, by_day)
    end = min(current().left() - 10, max(0.0, wait_s))
    t0 = asyncio.get_running_loop().time()
    done: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    while True:
        states = []
        for p in parts:
            if p in done:
                continue
            f = await c.json("GET", _url(f"userprofiles/{p[0]}/reports/{p[1]}/files/{p[2]}"), headers=_auth())
            st = str(f.get("status") or "")
            if st == "REPORT_AVAILABLE":
                link = (f.get("urls") or {}).get("apiUrl") or ""
                if not link:
                    raise ToolError("CM360 finished the report but sent no download link.")
                done[p] = parse_csv(await _download(link), fields)
            elif st in ("FAILED", "CANCELLED"):
                for q in parts:
                    await _delete(q[0], q[1])
                raise ToolError("CM360 couldn't build this report. Try fewer advertisers or a shorter date range.")
            else:
                states.append(st or "QUEUED")
        if len(done) == len(parts):
            break
        if asyncio.get_running_loop().time() - t0 + POLL_S > end:
            return {"status": "running", "report_ref": ref, "level": level, "by_day": by_day, "state": states[0],
                    "note": "CM360 is still building this report. Collect it later with get_report(report_ref)."}
        await asyncio.sleep(POLL_S)
    rows: list[dict[str, Any]] = []
    for p in parts:
        for r in done[p]:
            if r.get("account_id") not in accts:
                raise ToolError("The report included advertisers that weren't asked for.")
            rows.append(_shape(r, accts[r["account_id"]]))
    for p in parts:
        await _delete(p[0], p[1])
    cur = {a.get("currency") for a in accts.values()}
    return c.rows_out(rows, status="done", report_ref=ref, level=level,
                      currency=cur.pop() if len(cur) == 1 and None not in cur else None)


def _check(level: str, start_date: str, end_date: str) -> None:
    if level not in LEVELS:
        raise ToolError("level must be account, campaign, adset (placement) or ad.")
    for d in (start_date, end_date):
        if not _DATE.match(str(d)):
            raise ToolError(f"'{d}' isn't a YYYY-MM-DD date.")
        try:
            date.fromisoformat(d)
        except ValueError:
            raise ToolError(f"'{d}' isn't a real date.") from None
    if start_date > end_date:
        raise ToolError("start_date is after end_date.")


@c.tool(deadline_arg="deadline")
async def run_report(ctx: Context, accounts: list[dict], start_date: str, end_date: str, level: str = "campaign",
                     by_day: bool = False, wait_s: float = 40, deadline: float | None = None) -> dict[str, Any]:
    """Start a CM360 report for these advertisers (the account dicts from list_accounts) and wait up to wait_s.
    level: account (advertiser), campaign, adset (placement) or ad. spend is media cost; conversions and
    conversion_value are Floodlight click-through plus view-through. Returns rows when it's done, otherwise
    {status: running, report_ref}."""
    accts = _accounts(accounts)
    _check(level, start_date, end_date)
    fields = _fields(level, by_day)
    by_profile: dict[str, list[str]] = {}
    for aid, a in accts.items():
        by_profile.setdefault(a["profile_id"], []).append(aid)
    parts: list[tuple[str, str, str]] = []
    for pid, ids in by_profile.items():
        body = {"name": f"venxr {level} {start_date}..{end_date}", "type": "STANDARD", "format": "CSV",
                "criteria": {"dateRange": {"startDate": start_date, "endDate": end_date},
                             "dimensions": [{"name": d} for d in fields if d not in METRICS],
                             "metricNames": METRICS,
                             "dimensionFilters": [{"dimensionName": "advertiser", "id": i, "matchType": "EXACT"}
                                                  for i in ids]}}
        rep = await c.json("POST", _url(f"userprofiles/{pid}/reports"), headers=_auth(), json=body)
        rid = str(rep.get("id") or "")
        if not _ID.match(rid):
            raise ToolError("CM360 didn't create the report.")
        f = await c.json("POST", _url(f"userprofiles/{pid}/reports/{rid}/run"), headers=_auth(),
                         params={"synchronous": "false"})
        fid = str(f.get("id") or "")
        if not _ID.match(fid):
            await _delete(pid, rid)
            raise ToolError("CM360 didn't start the report.")
        parts.append((pid, rid, fid))
    return await _wait(parts, level, by_day, wait_s, accts)


@c.tool(deadline_arg="deadline")
async def get_report(ctx: Context, report_ref: str, accounts: list[dict], wait_s: float = 40,
                     deadline: float | None = None) -> dict[str, Any]:
    """Wait for a report started with run_report (its report_ref and the same accounts)."""
    m = _REF.match(str(report_ref or ""))
    if not m:
        raise ToolError("report_ref isn't one this connector gave out.")
    accts = _accounts(accounts)
    parts = [(a, b, f) for a, b, f in (p.split(":") for p in m.group(3).split(";"))]
    profiles = {a["profile_id"] for a in accts.values()}
    if any(p[0] not in profiles for p in parts):
        raise ToolError("report_ref doesn't belong to these accounts.")
    return await _wait(parts, m.group(1), m.group(2) == "1", wait_s, accts)


# ----------------------------------------------------------------------------- setup (QC)
# Setup levels (kit/setup.py): campaign = campaign, adset = placement, ad = one ad on one placement (an ad can sit on
# several placements; id "<placement>~<ad>"). Needs the dfatrafficking scope. CM360 doesn't review ads, so ads carry no
# review_status; targeting is set on the ad, so it goes in the ad's extra (placements have none).
CM_PLACEMENT = {"ACTIVE": ["PLACEMENT_STATUS_ACTIVE"], "PAUSED": ["PLACEMENT_STATUS_INACTIVE"],
                "REMOVED": ["PLACEMENT_STATUS_ARCHIVED", "PLACEMENT_STATUS_PERMANENTLY_ARCHIVED"]}
CM_MAP = {"PLACEMENT_STATUS_ACTIVE": "ACTIVE", "PLACEMENT_STATUS_INACTIVE": "PAUSED",
          "PLACEMENT_STATUS_ARCHIVED": "REMOVED", "PLACEMENT_STATUS_PERMANENTLY_ARCHIVED": "REMOVED"}
AD_TYPES = ["AD_SERVING_STANDARD_AD", "AD_SERVING_CLICK_TRACKER"]   # not the default, tracking or brand-safe ads
SETUP_LABELS = {"campaign": "Campaign", "adset": "Placement", "ad": "Ad"}


def _nums(vals: list[str] | None, what: str) -> list[str]:
    out = [str(v).strip() for v in vals or []]
    for v in out:
        if not _ID.match(v):
            raise ToolError(f"'{v}' isn't a valid {what} id.")
    return out


async def _list(profile: str, path: str, key: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    tok = None
    for _ in range(500):
        page = await c.json("GET", _url(f"userprofiles/{profile}/{path}"), headers=_auth(),
                            params={k: v for k, v in {**params, "maxResults": 1000, "pageToken": tok}.items()
                                    if v not in (None, "", [])})
        out += page.get(key) or []
        tok = page.get("nextPageToken")
        if not tok or not page.get(key):
            break
        if current().left() < 10:
            raise TimeoutError
    else:
        S.cut(key, len(out))
    return out


def _archived(want: set[str]) -> str | None:
    """The `archived` list filter for these statuses (None = both)."""
    live = bool(want - {"REMOVED"})
    return None if live and "REMOVED" in want else "false" if live else "true"


def _suffix(props: Any) -> str | None:
    p = props or {}
    return p.get("clickThroughUrlSuffix") if p.get("overrideInheritedSuffix") or "overrideInheritedSuffix" not in p \
        else None


def _click(ct: Any, pages: dict[str, str], default: str | None) -> str | None:
    ct = ct or {}
    return (ct.get("computedClickThroughUrl") or (default if ct.get("defaultLandingPage") else None)
            or pages.get(str(ct.get("landingPageId") or "")) or ct.get("customClickThroughUrl"))


async def _advertiser(aid: str, profile_id: str | None) -> tuple[str, dict[str, Any]]:
    """The user profile that can read this advertiser (the one given, or the first that can) and the advertiser."""
    if profile_id:
        pid = str(profile_id).strip()
        if not _ID.match(pid):
            raise ToolError("profile_id must be numeric, as list_accounts returned it.")
        return pid, await c.json("GET", _url(f"userprofiles/{pid}/advertisers/{aid}"), headers=_auth())
    for p in ((await c.json("GET", _url("userprofiles"), headers=_auth())).get("items") or [])[:50]:
        pid = str(p.get("profileId") or "")
        try:
            return pid, await c.json("GET", _url(f"userprofiles/{pid}/advertisers/{aid}"), headers=_auth(), retries=1)
        except ApiError as e:
            if e.status == 401:
                raise
    raise ToolError(f"No CM360 user profile of this login can read advertiser {aid}.")


# One level of an advertiser at a time, for picking objects: CM360's own list calls and the filter naming the parent.
LIST = {"campaign": ("campaigns", "advertiserIds"), "adset": ("placements", "campaignIds"),
        "ad": ("ads", "placementIds")}
LIST_STATES = ("ACTIVE", "PAUSED", "ARCHIVED")


def _status(level: str, o: dict[str, Any]) -> str:
    if o.get("archived"):
        return "ARCHIVED"
    return "ACTIVE" if level != "ad" or o.get("active") else "PAUSED"


@c.tool()
async def list_objects(ctx: Context, account_id: str, level: str, parent_id: str | None = None,
                       search: str | None = None, statuses: list[str] | None = None, after: str | None = None,
                       profile_id: str | None = None, limit: int = 200) -> dict[str, Any]:
    """One level of an advertiser, one page at a time: campaigns, placements (level adset; parent_id: a campaign) or
    ads (level ad; parent_id: a placement). Each item: id, name, status (ACTIVE, PAUSED for an inactive ad,
    ARCHIVED) and parent_id. search: part of a name (CM360's own search). statuses keeps only those (default ACTIVE
    and PAUSED). Pass next_after back as after."""
    aid = c.allow(account_id)
    if level not in LIST:
        raise ToolError("level must be campaign, adset (placement) or ad.")
    want = {str(v).upper() for v in statuses or ["ACTIVE", "PAUSED"]}
    if want - set(LIST_STATES):
        raise ToolError(f"statuses are among {', '.join(LIST_STATES)}.")
    if parent_id is not None and (level == "campaign" or not _ID.match(str(parent_id))):
        raise ToolError("parent_id is the numeric id of the level above (none for campaigns).")
    profile, _adv = await _advertiser(aid, profile_id)
    path, by = LIST[level]
    params: dict[str, Any] = {"maxResults": max(1, min(int(limit), 1000)), "pageToken": after,
                              "archived": _archived({"REMOVED" if w == "ARCHIVED" else "ACTIVE" for w in want}),
                              by: str(parent_id) if parent_id else aid if level == "campaign" else None,
                              "advertiserId": aid if level != "campaign" else None,
                              "searchString": (search or "").strip()[:100] or None}
    if level == "ad" and want & {"ACTIVE", "PAUSED"} != {"ACTIVE", "PAUSED"} and "ARCHIVED" not in want:
        params["active"] = "true" if "ACTIVE" in want else "false"
    page = await c.json("GET", _url(f"userprofiles/{profile}/{path}"), headers=_auth(),
                        params={k: v for k, v in params.items() if v not in (None, "")})
    items = []
    for o in page.get(path) or []:
        st = _status(level, o)
        if st not in want:
            continue
        parent = (str(o.get("campaignId") or "") if level == "adset" else
                  str(parent_id) if level == "ad" and parent_id else
                  next((str(x.get("placementId")) for x in o.get("placementAssignments") or []), "") if level == "ad"
                  else "")
        items.append({"id": str(o.get("id")), "name": o.get("name") or "", "status": st, "parent_id": parent or None})
    return {"account_id": aid, "level": level, "items": items, "next_after": page.get("nextPageToken") or None}


# What CM360 is for venxr (kit/describe.py): its levels, money unit and how list_objects lists them.
D.register(c, D.describe_answer(
    label="Campaign Manager 360", color="#1e8e3e", money="major",
    paging={"cursor_out": "next_after", "cursor_in": "after"},
    levels=[{"key": "campaign", "label": "Campaign", "parent": None},
            {"key": "adset", "label": "Placement", "parent": "campaign", "parent_field": "parent_id"},
            {"key": "ad", "label": "Ad", "parent": "adset", "parent_field": "parent_id"}],
    list_tool="list_objects",
    inputs={"account": "account_id", "level": "level", "parent": "parent_id", "search": "search",
            "statuses": "statuses", "cursor": "after"},
    items="items", status="status", active=["ACTIVE"]))


@c.tool(deadline_arg="deadline")
async def get_setup(ctx: Context, account_id: str, levels: list[str] | None = None,
                    campaign_ids: list[str] | None = None, adset_ids: list[str] | None = None,
                    ad_ids: list[str] | None = None, statuses: list[str] | None = None, max_ads: int = 5000,
                    profile_id: str | None = None, deadline: float | None = None) -> dict[str, Any]:
    """Campaigns, placements (level adset) and ads (one per placement they sit on, id "<placement>~<ad>") of one
    advertiser as they are set up: status, flight dates, pricing, click-through (landing page) URLs with the URL
    suffix they inherit, creative assignments and ad targeting. profile_id is the user profile from list_accounts
    (found automatically when left out). The shared setup shape (kit/setup.py), for quality checks."""
    aid = c.allow(account_id)
    if not _ID.match(aid):
        raise ToolError("account_id is a numeric CM360 advertiser id.")
    lv, want = S.levels_arg(levels), S.statuses_arg(statuses)
    cids, pids = _nums(campaign_ids, "campaign"), _nums(adset_ids, "placement")
    pairs = {str(a).strip() for a in ad_ids or []}
    _nums([x for p in pairs for x in p.split("~")], "ad")
    pid, adv = await _advertiser(aid, profile_id)
    currency, _tz = await _account_info(pid, str(adv.get("accountId") or ""))
    adv_suffix = (adv.get("clickThroughUrlSuffixProperties") or {}).get("clickThroughUrlSuffix")
    got_c, got_p = await asyncio.gather(          # the two lists ask for different things: read together
        _list(pid, "campaigns", "campaigns", {"advertiserIds": aid, "ids": cids, "archived": _archived(want)}),
        _list(pid, "placements", "placements", {
            "advertiserIds": aid, "campaignIds": cids, "ids": pids,
            "activeStatus": [s for w in sorted(want) for s in CM_PLACEMENT.get(w, [])]})
        if ("adset" in lv or "ad" in lv) else asyncio.sleep(0, []))
    raw_c = [cp for cp in got_c
             if (not cids or str(cp.get("id")) in cids)
             and S.keep("REMOVED" if cp.get("archived") else "ACTIVE", want)]
    kept_c = {str(x.get("id")) for x in raw_c}
    raw_p = [p for p in got_p
             if str(p.get("campaignId")) in kept_c and (not pids or str(p.get("id")) in pids)
             and S.keep(S.shared_status(p.get("activeStatus"), CM_MAP), want)]
    live = want & {"ACTIVE", "PAUSED"}
    act = None if "REMOVED" in want or len(live) != 1 else "true" if "ACTIVE" in live else "false"
    raw_a = await _list(pid, "ads", "ads", {
        "advertiserId": aid, "campaignIds": cids, "placementIds": [str(p.get("id")) for p in raw_p] if pids else [],
        "ids": sorted({p.split("~")[-1] for p in pairs}), "type": AD_TYPES, "archived": _archived(want),
        "active": act}) if "ad" in lv and raw_p else []
    page_ids = {str(cp.get("defaultLandingPageId")) for cp in raw_c if cp.get("defaultLandingPageId")}
    for a in raw_a:
        for ct in [a.get("clickThroughUrl")] + [x.get("clickThroughUrl") for x in
                                                (a.get("creativeRotation") or {}).get("creativeAssignments") or []]:
            if ct and ct.get("landingPageId") and not ct.get("computedClickThroughUrl"):
                page_ids.add(str(ct["landingPageId"]))
    pages: dict[str, str] = {}
    if page_ids:
        for lp in await _list(pid, "advertiserLandingPages", "landingPages", {"advertiserIds": aid,
                                                                              "ids": sorted(page_ids)[:1000]}):
            pages[str(lp.get("id"))] = str(lp.get("url") or "")
    camps: dict[str, dict[str, Any]] = {}
    craw: dict[str, dict[str, Any]] = {}
    for cp in raw_c:
        cid = str(cp.get("id"))
        craw[cid] = cp
        camps[cid] = S.obj(
            "campaign", id=cid, name=cp.get("name"), status="REMOVED" if cp.get("archived") else "ACTIVE",
            start=cp.get("startDate"), end=cp.get("endDate"),
            extra={"default_landing_page": pages.get(str(cp.get("defaultLandingPageId") or "")),
                   "url_suffix": _suffix(cp.get("clickThroughUrlSuffixProperties")) or adv_suffix,
                   "external_id": cp.get("externalId")})
    places: dict[str, dict[str, Any]] = {}
    for p in raw_p:
        ps = p.get("pricingSchedule") or {}
        periods = ps.get("pricingPeriods") or []
        kind = str(ps.get("pricingType") or "").removeprefix("PRICING_TYPE_") or None
        rates = [int(x["rateOrCostNanos"]) / 1e9 for x in periods if x.get("rateOrCostNanos") not in (None, "")]
        size = p.get("size") or {}
        places[str(p.get("id"))] = S.obj(
            "adset", id=p.get("id"), name=p.get("name"), campaign_id=p.get("campaignId"),
            status=S.shared_status(p.get("activeStatus"), CM_MAP), bid_strategy=kind,
            bid_amount=round(rates[0], 2) if rates and kind and not kind.startswith("FLAT_RATE") else None,
            lifetime_budget=round(sum(rates), 2) if rates and kind and kind.startswith("FLAT_RATE") else None,
            start=ps.get("startDate"), end=ps.get("endDate"),
            extra={"site_id": str(p.get("siteId") or "") or None, "compatibility": p.get("compatibility"),
                   "size": f"{size['width']}x{size['height']}" if size.get("width") and size.get("height") else None,
                   "pricing_type": kind, "planned_units": sum(int(x.get("units") or 0) for x in periods) or None,
                   "payment_source": p.get("paymentSource"), "workflow_status": p.get("status"),
                   "placement_group_id": str(p.get("placementGroupId") or "") or None,
                   "ssl_required": p.get("sslRequired")})
    ads: list[dict[str, Any]] = []
    truncated = False
    cap = max(1, min(int(max_ads or 5000), 50000))
    for a in raw_a if "ad" in lv else []:
        st = "REMOVED" if a.get("archived") else "ACTIVE" if a.get("active") else "PAUSED"
        if not S.keep(st, want):
            continue
        cid = str(a.get("campaignId"))
        cp = craw.get(cid, {})
        default = pages.get(str(cp.get("defaultLandingPageId") or ""))
        rot = [x for x in (a.get("creativeRotation") or {}).get("creativeAssignments") or []]
        urls = [u for u in [_click(x.get("clickThroughUrl"), pages, default) for x in rot if x.get("active", True)]
                + [_click(a.get("clickThroughUrl"), pages, default)] if u]
        suffix = _suffix(a.get("clickThroughUrlSuffixProperties")) or camps.get(cid, {}).get("extra", {}).get("url_suffix")
        geo, tech = a.get("geoTargeting") or {}, a.get("technologyTargeting") or {}
        fc = (a.get("deliverySchedule") or {}).get("frequencyCap")
        for pa in a.get("placementAssignments") or []:
            plid = str(pa.get("placementId"))
            oid = f"{plid}~{a.get('id')}"
            if plid not in places or (pairs and oid not in pairs and str(a.get("id")) not in pairs):
                continue
            if len(ads) >= cap:
                truncated = True
                break
            ads.append(S.obj(
                "ad", id=oid, name=a.get("name"), campaign_id=cid, adset_id=plid, status=st,
                format=str(a.get("compatibility") or "").lower() or None, link_url=urls[0] if urls else None,
                url_parameters=suffix,
                extra={"ad_type": str(a.get("type") or "").removeprefix("AD_SERVING_") or None,
                       "click_through_urls": urls, "creative_ids": [str(x.get("creativeId")) for x in rot],
                       "placement_assignment_active": pa.get("active"),
                       "start_time": a.get("startTime"), "end_time": a.get("endTime"),
                       "countries": [x.get("name") or x.get("countryCode") for x in geo.get("countries") or []],
                       "regions": [x.get("name") for x in geo.get("regions") or []],
                       "cities": [x.get("name") for x in geo.get("cities") or []],
                       "exclude_countries": geo.get("excludeCountries"),
                       "languages": [x.get("name") for x in (a.get("languageTargeting") or {}).get("languages") or []],
                       "platform_types": [x.get("name") for x in tech.get("platformTypes") or []],
                       "frequency_cap": bool(fc and fc.get("impressions")), "ssl_compliant": a.get("sslCompliant")}))
        if truncated:
            break
    return S.setup_result("account_id", aid, currency=currency, labels=SETUP_LABELS,
                          campaigns=list(camps.values()) if "campaign" in lv else [],
                          adsets=list(places.values()) if "adset" in lv else [], ads=ads, truncated=truncated)


def main() -> None:
    c.run(8000)


if __name__ == "__main__":
    main()
