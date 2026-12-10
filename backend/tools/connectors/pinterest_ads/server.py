"""Pinterest Ads connector (MCP server). Read-only, Pinterest API v5.

Tools:
- list_accounts: the ad accounts this login can read (own and shared through Business Access)
- run_report: performance by account, campaign, ad group or ad over a date range, in venxr's shared column names.
  Ranges within the last 90 days use the synchronous analytics endpoints and answer right away. Older or longer
  ranges (up to 914 days back, 186 days per report) start an asynchronous report and wait for it up to `wait_s`;
  returns the rows, or {status: "running", report_ref} to collect later
- get_report: wait for a report started earlier (report_ref) and return its rows when it's done
- get_setup: campaigns, ad groups and ads as they are set up, in the shared setup shape (kit/setup.py) for QC

venxr's levels in Pinterest's names: adset = ad group, ad = ad (Pinterest's reports call it pin promotion).
Money columns arrive in micro units of the account's currency and are divided by 1,000,000. Days are UTC.
The person's Pinterest OAuth token arrives as X-Platform-Token.
"""
from __future__ import annotations

import asyncio
import os
import re
from datetime import date, datetime, timezone
from fnmatch import fnmatch
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from kit import ApiError, Connector, Context, ToolError, current
from kit import describe as D
from kit import setup as S

API = os.getenv("PINTEREST_API_URL", "https://api.pinterest.com").rstrip("/") + "/v5"
# async report files are pre-signed links on Pinterest's S3 buckets (pinterest-<city>.s3.<region>.amazonaws.com)
REPORT_HOSTS = [h.strip().lower() for h in os.getenv(
    "PINTEREST_REPORT_HOSTS", "pinterest-*.s3.amazonaws.com,pinterest-*.s3.*.amazonaws.com").split(",") if h.strip()]
POLL_S = float(os.getenv("PINTEREST_POLL_S", "5"))
SYNC_BACK = 89          # sync analytics: start at most 90 days back (UTC), range at most 90 days
ASYNC_BACK = 913        # async reports: start at most 914 days back, range at most 186 days
ASYNC_SPAN = 186
MAX_ACCOUNTS = 50
_ID = re.compile(r"^\d{1,18}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_PART = r"\d{1,18}:[^;\s]{1,512}"
_REF = re.compile(rf"^(account|campaign|adset|ad)\.([01])/({_PART}(?:;{_PART}){{0,{MAX_ACCOUNTS - 1}}})$")

c = Connector("pinterest_ads", "Pinterest Ads", account_key="account_id",
              instructions="Read-only access to Pinterest Ads: ad accounts and performance reports.")

# venxr level -> (async report level, list path, sync id parameter, id column)
LEVELS = {"account": ("ADVERTISER", "", "", ""),
          "campaign": ("CAMPAIGN", "campaigns", "campaign_ids", "CAMPAIGN_ID"),
          "adset": ("AD_GROUP", "ad_groups", "ad_group_ids", "AD_GROUP_ID"),
          "ad": ("PIN_PROMOTION", "ads", "ad_ids", "AD_ID")}
# Pinterest column -> shared column. *_1 columns are paid (first-order) events, *_2 earned ones.
METRICS = {"SPEND_IN_MICRO_DOLLAR": "spend", "IMPRESSION_1": "impressions", "CLICKTHROUGH_1": "clicks",
           "TOTAL_CONVERSIONS": "conversions", "TOTAL_CHECKOUT_VALUE_IN_MICRO_DOLLAR": "conversion_value",
           "OUTBOUND_CLICK_1": "outbound_clicks", "REPIN_1": "saves", "IMPRESSION_2": "earned_impressions",
           "TOTAL_ENGAGEMENT": "engagements", "TOTAL_CHECKOUT": "checkouts", "VIDEO_3SEC_VIEWS_1": "video_views",
           "LEADS": "leads"}
_MICRO = {"spend", "conversion_value"}
_FLOAT = {"conversions"}
# entity columns asked for in async reports, per level
NAMES = {"account": [], "campaign": ["CAMPAIGN_ID", "CAMPAIGN_NAME"],
         "adset": ["CAMPAIGN_ID", "CAMPAIGN_NAME", "AD_GROUP_ID", "AD_GROUP_NAME"],
         "ad": ["CAMPAIGN_ID", "CAMPAIGN_NAME", "AD_GROUP_ID", "AD_GROUP_NAME", "AD_ID", "AD_NAME", "PIN_ID"]}
STATUSES = ["ACTIVE", "PAUSED", "ARCHIVED"]     # drafts never served


def _auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {current().token}"}


def _today() -> date:
    return datetime.now(timezone.utc).date()


# ----------------------------------------------------------------------------- accounts
def _account(a: dict[str, Any]) -> dict[str, Any]:
    owner = a.get("owner") or {}
    return {"id": str(a.get("id")), "name": a.get("name"), "currency": a.get("currency"),
            "timezone": a.get("time_zone"), "status": None, "country": a.get("country"),
            "owner": owner.get("username"), "permissions": a.get("permissions") or []}


async def _pages(path: str, params: dict[str, Any], limit: int = 200) -> list[dict[str, Any]]:
    """Every item of a bookmark-paginated list."""
    out: list[dict[str, Any]] = []
    bm = None
    for _ in range(limit):
        page = await c.json("GET", f"{API}/{path}", headers=_auth(),
                            params={**params, "page_size": 250, **({"bookmark": bm} if bm else {})})
        out += [x for x in page.get("items") or [] if isinstance(x, dict)]
        bm = page.get("bookmark")
        if not bm:
            return out
    S.cut(path.rsplit("/", 1)[-1], len(out))
    return out


@c.tool()
async def list_accounts(ctx: Context) -> dict[str, Any]:
    """Every Pinterest ad account this login can read (its own and ones shared with it through Business Access),
    with currency, time zone, country, owner and this login's roles. Pinterest accounts have no status here."""
    items = await _pages("ad_accounts", {"include_shared_accounts": "true"}, limit=50)
    out = c.only_allowed(sorted((_account(a) for a in items if a.get("id")),
                                key=lambda a: (str(a.get("name") or ""), a["id"])))
    return {"accounts": out, "count": len(out)}


async def _with_details(acct: dict[str, Any]) -> dict[str, Any]:
    """Name and currency from Pinterest when the caller didn't send them."""
    if acct.get("currency") and acct.get("name"):
        return acct
    a = await c.json("GET", f"{API}/ad_accounts/{acct['id']}", headers=_auth())
    return {**acct, "name": acct.get("name") or a.get("name"), "currency": acct.get("currency") or a.get("currency")}


# ----------------------------------------------------------------------------- rows
def _num(col: str, v: Any) -> float | int:
    try:
        f = float(v or 0)
    except (TypeError, ValueError):
        f = 0.0
    if col in _MICRO:
        return round(f / 1_000_000, 2)
    return round(f, 4) if col in _FLOAT else int(f)


def _id(v: Any) -> str | None:
    return None if v in (None, "") else str(v)


def _row(acct: dict[str, Any], level: str, by_day: bool, raw: dict[str, Any],
         names: dict[str, Any] | None = None) -> dict[str, Any]:
    row: dict[str, Any] = {"account_id": acct["id"], "account_name": acct.get("name"),
                           "currency": acct.get("currency")}
    n = names or {}
    if by_day:
        row["date"] = str(raw.get("DATE") or "")[:10] or None
    if level != "account":
        row["campaign_id"] = _id(raw.get("CAMPAIGN_ID")) or n.get("campaign_id")
        row["campaign_name"] = raw.get("CAMPAIGN_NAME") or n.get("campaign_name")
    if level in ("adset", "ad"):
        row["adset_id"] = _id(raw.get("AD_GROUP_ID")) or n.get("adset_id")
        row["adset_name"] = raw.get("AD_GROUP_NAME") or n.get("adset_name")
    if level == "ad":
        row["ad_id"] = _id(raw.get("AD_ID") or raw.get("PIN_PROMOTION_ID")) or n.get("ad_id")
        row["ad_name"] = raw.get("AD_NAME") or raw.get("PIN_PROMOTION_NAME") or n.get("ad_name") or ""
        row["pin_id"] = _id(raw.get("PIN_ID")) or n.get("pin_id")
    for col, name in METRICS.items():
        row[name] = _num(name, raw.get(col))
    return row


def _active(r: dict[str, Any]) -> bool:
    return any(r.get(k) for k in ("spend", "impressions", "clicks", "conversions", "conversion_value",
                                  "earned_impressions"))


# ----------------------------------------------------------------------------- synchronous analytics
async def _names(aid: str, level: str) -> dict[str, dict[str, Any]]:
    """id at this level -> its names and parents, from the campaign / ad group / ad lists."""
    base = {"entity_statuses": STATUSES}
    camps = {str(x["id"]): x for x in await _pages(f"ad_accounts/{aid}/campaigns", base) if x.get("id")}
    groups = ({str(x["id"]): x for x in await _pages(f"ad_accounts/{aid}/ad_groups", base) if x.get("id")}
              if level in ("adset", "ad") else {})
    ads = ({str(x["id"]): x for x in await _pages(f"ad_accounts/{aid}/ads", base) if x.get("id")}
           if level == "ad" else {})

    def camp(cid: Any) -> dict[str, Any]:
        cid = _id(cid)
        return {"campaign_id": cid, "campaign_name": (camps.get(cid or "") or {}).get("name")}

    def group(gid: Any) -> dict[str, Any]:
        gid = _id(gid)
        g = groups.get(gid or "") or {}
        return {**camp(g.get("campaign_id")), "adset_id": gid, "adset_name": g.get("name")}

    def ad(i: str, a: dict[str, Any]) -> dict[str, Any]:
        g = group(a.get("ad_group_id"))
        if not g["campaign_id"]:
            g.update(camp(a.get("campaign_id")))
        return {**g, "ad_id": i, "ad_name": a.get("name") or "", "pin_id": _id(a.get("pin_id"))}

    if level == "campaign":
        return {i: camp(i) for i in camps}
    if level == "adset":
        return {i: group(i) for i in groups}
    return {i: ad(i, a) for i, a in ads.items()}


async def _sync_rows(acct: dict[str, Any], start: date, end: date, level: str, by_day: bool) -> list[dict[str, Any]]:
    aid = acct["id"]
    params: dict[str, Any] = {"start_date": start.isoformat(), "end_date": end.isoformat(),
                              "columns": ",".join(METRICS), "granularity": "DAY" if by_day else "TOTAL"}
    if level == "account":
        body = await c.json("GET", f"{API}/ad_accounts/{aid}/analytics", headers=_auth(), params=params)
        return [_row(acct, level, by_day, r) for r in body or [] if isinstance(r, dict)]
    _, path, idparam, idcol = LEVELS[level]
    names = await _names(aid, level)
    ids = sorted(names, key=lambda i: (len(i), i))
    rows: list[dict[str, Any]] = []
    for k in range(0, len(ids), 250):              # the analytics endpoints take up to 250 ids per call
        body = await c.json("GET", f"{API}/ad_accounts/{aid}/{path}/analytics", headers=_auth(),
                            params={**params, idparam: ids[k:k + 250]})
        for r in body or []:
            if isinstance(r, dict):
                key = _id(r.get(idcol) or (r.get("PIN_PROMOTION_ID") if level == "ad" else None)) or ""
                row = _row(acct, level, by_day, r, names.get(key) or {})
                if _active(row):
                    rows.append(row)
    return rows


# ----------------------------------------------------------------------------- asynchronous reports
def _host_ok(host: str) -> bool:
    return any(fnmatch(host, p) for p in REPORT_HOSTS)


async def _download(url: str) -> Any:
    u = urlparse(url)
    host = (u.hostname or "").lower()
    local = host in ("127.0.0.1", "localhost")
    if not _host_ok(host) or (u.scheme != "https" and not (u.scheme == "http" and local)):
        raise ToolError("Pinterest sent a report link venxr doesn't download from.")
    r = await c.request("GET", url)
    try:
        return r.json()
    except ValueError:
        raise ToolError("Pinterest's report file isn't JSON.") from None


def parse_report(body: Any) -> list[dict[str, Any]]:
    """A JSON report file: rows grouped under each entity id ({id: [row, ...]}), or a plain list of rows."""
    if isinstance(body, list):
        return [r for r in body if isinstance(r, dict)]
    if isinstance(body, dict):
        out: list[dict[str, Any]] = []
        for v in body.values():
            if isinstance(v, list):
                out += [r for r in v if isinstance(r, dict)]
            elif isinstance(v, dict):
                out.append(v)
        return out
    return []


async def _start(acct: dict[str, Any], start: date, end: date, level: str, by_day: bool) -> str:
    body = {"start_date": start.isoformat(), "end_date": end.isoformat(),
            "granularity": "DAY" if by_day else "TOTAL", "level": LEVELS[level][0],
            "columns": NAMES[level] + list(METRICS), "report_format": "JSON"}
    try:
        r = await c.json("POST", f"{API}/ad_accounts/{acct['id']}/reports", headers=_auth(), json=body)
    except ApiError as e:
        raise ApiError(f"account {acct['id']}: {e}", e.status) from None
    tok = str(r.get("token") or "")
    if not tok or not re.fullmatch(r"[^;\s]{1,512}", tok):
        raise ToolError("Pinterest didn't start the report.")
    return tok


async def _wait(parts: list[tuple[str, str]], level: str, by_day: bool, wait_s: float,
                accts: dict[str, dict[str, Any]]) -> dict[str, Any]:
    ref = f"{level}.{int(by_day)}/" + ";".join(":".join(p) for p in parts)
    end = min(current().left() - 10, max(0.0, wait_s))
    t0 = asyncio.get_running_loop().time()
    done: dict[tuple[str, str], list[dict[str, Any]]] = {}
    while True:
        states = []
        for p in parts:
            if p in done:
                continue
            try:
                st = await c.json("GET", f"{API}/ad_accounts/{p[0]}/reports", headers=_auth(), params={"token": p[1]})
            except ApiError as e:
                raise ApiError(f"account {p[0]}: {e}", e.status) from None
            s = str(st.get("report_status") or "")
            if s == "FINISHED":
                if not st.get("url"):
                    raise ToolError("Pinterest finished the report but sent no download link.")
                done[p] = parse_report(await _download(str(st["url"])))
            elif s in ("EXPIRED", "DOES_NOT_EXIST"):
                raise ToolError("This Pinterest report has expired (they are kept for an hour). Run it again.")
            elif s in ("FAILED", "CANCELLED"):
                raise ToolError("Pinterest couldn't build this report. Try fewer accounts or a shorter date range.")
            else:
                states.append(s or "IN_PROGRESS")
        if len(done) == len(parts):
            break
        if asyncio.get_running_loop().time() - t0 + POLL_S > end:
            return {"status": "running", "report_ref": ref, "level": level, "by_day": by_day, "state": states[0],
                    "note": "Pinterest is still building this report. Collect it later with get_report(report_ref)."}
        await asyncio.sleep(POLL_S)
    rows: list[dict[str, Any]] = []
    for p in parts:
        acct = accts[p[0]]
        got = [_row(acct, level, by_day, r) for r in done[p]]
        rows += [r for r in got if level == "account" or _active(r)]
    return _out(rows, accts, level, report_ref=ref)


# ----------------------------------------------------------------------------- tools
def _out(rows: list[dict[str, Any]], accts: dict[str, dict[str, Any]], level: str, **extra: Any) -> dict[str, Any]:
    rows.sort(key=lambda r: tuple(str(r.get(k) or "") for k in ("account_id", "date", "campaign_id", "adset_id",
                                                                 "ad_id")))
    curs = sorted({str(a["currency"]) for a in accts.values() if a.get("currency")})
    return c.rows_out(rows, status="done", currency=curs[0] if len(curs) == 1 else None, level=level, **extra)


def _accounts(accounts: list[dict]) -> dict[str, dict[str, Any]]:
    accts: dict[str, dict[str, Any]] = {}
    for a in accounts or []:
        if not isinstance(a, dict):
            raise ToolError("accounts must be the account objects list_accounts returned.")
        aid = c.allow(a.get("id"))
        if not _ID.match(aid):
            raise ToolError(f"'{aid}' isn't a Pinterest ad account id (digits).")
        accts.setdefault(aid, {**a, "id": aid})
    if not accts:
        raise ToolError("Which accounts? Pass accounts from list_accounts.")
    if len(accts) > MAX_ACCOUNTS:
        raise ToolError(f"Pass up to {MAX_ACCOUNTS} accounts.")
    return accts


def _dates(start_date: str, end_date: str) -> tuple[date, date]:
    for d in (start_date, end_date):
        if not _DATE.match(str(d)):
            raise ToolError(f"'{d}' isn't a YYYY-MM-DD date.")
    try:
        start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
    except ValueError:
        raise ToolError("start_date or end_date isn't a real date.") from None
    if start > end:
        raise ToolError("start_date is after end_date.")
    return start, end


async def _details(accts: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    sem = asyncio.Semaphore(4)

    async def one(a: dict[str, Any]) -> dict[str, Any]:
        async with sem:
            return await _with_details(a)
    got = await asyncio.gather(*(one(a) for a in accts.values()))
    return {a["id"]: a for a in got}


@c.tool(deadline_arg="deadline")
async def run_report(ctx: Context, accounts: list[dict], start_date: str, end_date: str, level: str = "campaign",
                     by_day: bool = False, wait_s: float = 40, deadline: float | None = None) -> dict[str, Any]:
    """Performance for up to 50 ad accounts (as list_accounts returned them) over a date range, optionally per day
    (UTC days). level: account, campaign, adset (Pinterest ad group) or ad. Columns use venxr's shared names:
    spend (account currency), impressions and clicks (paid), conversions (all Pinterest Tag conversions),
    conversion_value (checkout value), plus outbound_clicks, saves, earned_impressions, engagements, checkouts,
    video_views, leads and pin_id (ad level). Ranges within the last 90 days answer right away; older ones (up to
    914 days back, 186 days at a time) are built as a report: returns rows when done, otherwise
    {status: running, report_ref}."""
    accts = _accounts(accounts)
    if level not in LEVELS:
        raise ToolError("level must be account, campaign, adset (ad group) or ad.")
    start, end = _dates(start_date, end_date)
    today = _today()
    back, span = (today - start).days, (end - start).days + 1
    if back > ASYNC_BACK:
        raise ToolError("Pinterest keeps ads reporting for about 914 days; start_date is earlier than that.")
    accts = await _details(accts)
    if back <= SYNC_BACK and span <= 90:
        sem = asyncio.Semaphore(3)

        async def one(a: dict[str, Any]) -> list[dict[str, Any]]:
            async with sem:
                try:
                    return await _sync_rows(a, start, end, level, by_day)
                except ApiError as e:
                    raise ApiError(f"account {a['id']}: {e}", e.status) from None
        parts = await asyncio.gather(*(one(a) for a in accts.values()))
        return _out([r for p in parts for r in p], accts, level)
    if span > ASYNC_SPAN:
        raise ToolError("For dates more than 90 days ago Pinterest reports cover up to 186 days at a time. "
                        "Split the range.")
    sem = asyncio.Semaphore(4)

    async def begin(a: dict[str, Any]) -> tuple[str, str]:
        async with sem:
            return a["id"], await _start(a, start, end, level, by_day)
    tokens = await asyncio.gather(*(begin(a) for a in accts.values()))
    current().notes.append("Older than 90 days or longer than 90 days: Pinterest built this as a report.")
    return await _wait(list(tokens), level, by_day, wait_s, accts)


@c.tool(deadline_arg="deadline")
async def get_report(ctx: Context, report_ref: str, accounts: list[dict], wait_s: float = 40,
                     deadline: float | None = None) -> dict[str, Any]:
    """Wait for a report started with run_report (its report_ref and the same accounts). Pinterest keeps a
    finished report for an hour."""
    m = _REF.match(str(report_ref or ""))
    if not m:
        raise ToolError("report_ref isn't one this connector gave out.")
    accts = _accounts(accounts)
    parts = [tuple(p.split(":", 1)) for p in m.group(3).split(";")]
    if any(p[0] not in accts for p in parts):
        raise ToolError("report_ref doesn't belong to these accounts.")
    accts = await _details({p[0]: accts[p[0]] for p in parts})
    return await _wait([(p[0], p[1]) for p in parts], m.group(1), m.group(2) == "1", wait_s, accts)


# ----------------------------------------------------------------------------- setup (QC)
LABELS = {"campaign": "Campaign", "adset": "Ad group", "ad": "Ad"}
PIN_STATUS = {"DELETED_DRAFT": "REMOVED"}
PIN_WANT = {"ACTIVE": ["ACTIVE"], "PAUSED": ["PAUSED"], "REMOVED": ["ARCHIVED", "DELETED_DRAFT"], "DRAFT": ["DRAFT"]}
REVIEW = {"APPROVED": "APPROVED", "PENDING": "PENDING", "REJECTED": "REJECTED"}
_AGE = re.compile(r"^(\d+)(?:-(\d+)|\+)$")


def _ids_arg(vals: list[str] | None, what: str) -> list[str]:
    out = [str(v).strip() for v in vals or []]
    for v in out:
        if not _ID.match(v):
            raise ToolError(f"'{v}' isn't a valid Pinterest {what} id.")
    return out


def _micro(v: Any) -> float | None:
    try:
        return round(int(v) / 1_000_000, 2) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _when(ts: Any, tz: ZoneInfo) -> str | None:
    """Unix seconds -> the date in the account's time zone."""
    try:
        return datetime.fromtimestamp(int(ts), tz=tz).date().isoformat() if ts not in (None, "") else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None


async def _listed(path: str, base: dict[str, Any], key: str, ids: list[str], cap: int | None = None,
                  keep: Any = None) -> list[dict[str, Any]]:
    """A list filtered by up to 250 ids per call (one call set per chunk), kept by `keep`, stopping past `cap`."""
    out: list[dict[str, Any]] = []
    for k in range(0, max(len(ids), 1), 250):
        params = {**base, **({key: ids[k:k + 250]} if ids else {})}
        bm = None
        for _ in range(200):
            page = await c.json("GET", f"{API}/{path}", headers=_auth(),
                                params={**params, "page_size": 250, **({"bookmark": bm} if bm else {})})
            out += [x for x in page.get("items") or [] if isinstance(x, dict) and (keep is None or keep(x))]
            bm = page.get("bookmark")
            if not bm or (cap is not None and len(out) > cap):
                break
        else:
            S.cut(path.rsplit("/", 1)[-1], len(out))
        if cap is not None and len(out) > cap:
            break
    return out


def _targeting(spec: Any) -> dict[str, Any]:
    t = spec if isinstance(spec, dict) else {}
    locs = [str(x) for x in (t.get("LOCATION") or []) + (t.get("GEO") or [])]
    ages = [m.groups() for a in t.get("AGE_BUCKET") or [] for m in [_AGE.match(str(a))] if m]
    sexes = {str(x).lower() for x in t.get("GENDER") or []}
    return {"countries": [x for x in locs if re.fullmatch(r"[A-Z]{2}", x)],
            "regions": [x for x in locs if not re.fullmatch(r"[A-Z]{2}", x)],
            "languages": t.get("LOCALE") or [], "devices": t.get("APPTYPE") or [],
            "age_min": min(int(a) for a, _ in ages) if ages else None,
            "age_max": None if not ages or any(b is None for _, b in ages) else max(int(b) for _, b in ages),
            "genders": "women" if sexes == {"female"} else "men" if sexes == {"male"} else "all",
            "audiences": t.get("AUDIENCE_INCLUDE") or [], "excluded_audiences": t.get("AUDIENCE_EXCLUDE") or [],
            "interests": t.get("INTEREST") or [], "keywords": t.get("KEYWORD") or []}


# One level of an ad account at a time, for picking objects: (list, the filter naming the parent, the parent key).
LIST = {"campaign": ("campaigns", None, None), "adset": ("ad_groups", "campaign_ids", "campaign_id"),
        "ad": ("ads", "ad_group_ids", "ad_group_id")}
LIST_STATES = ("ACTIVE", "PAUSED", "ARCHIVED", "DRAFT")


@c.tool()
async def list_objects(ctx: Context, account_id: str, level: str, parent_id: str | None = None,
                       statuses: list[str] | None = None, after: str | None = None, limit: int = 100) -> dict[str, Any]:
    """One level of an ad account, one page at a time: campaigns, ad groups (level adset; parent_id: a campaign) or
    ads (level ad; parent_id: an ad group). Each item: id, name, status (ACTIVE, PAUSED, ARCHIVED, DRAFT) and
    parent_id. statuses keeps only those (default ACTIVE and PAUSED). Pass next_after back as after."""
    aid = c.allow(account_id)
    if level not in LIST:
        raise ToolError("level must be campaign, adset (ad group) or ad.")
    path, by, parent_key = LIST[level]
    if parent_id is not None and (by is None or not str(parent_id).isdigit()):
        raise ToolError("parent_id is the numeric id of the level above (none for campaigns).")
    want = [str(v).upper() for v in statuses or ["ACTIVE", "PAUSED"]]
    if any(v not in LIST_STATES for v in want):
        raise ToolError(f"statuses are among {', '.join(LIST_STATES)}.")
    params: list[tuple[str, Any]] = [("entity_statuses", v) for v in want] + \
        [("page_size", max(1, min(int(limit), 250)))] + ([(by, str(parent_id))] if parent_id else []) + \
        ([("bookmark", after)] if after else [])
    page = await c.json("GET", f"{API}/ad_accounts/{aid}/{path}", headers=_auth(), params=params)
    items = [{"id": str(o.get("id")), "name": o.get("name") or "", "status": str(o.get("status") or "").upper(),
              "parent_id": str(o.get(parent_key) or "") or None if parent_key else None}
             for o in page.get("items") or [] if isinstance(o, dict) and o.get("id")]
    return {"account_id": aid, "level": level, "items": items, "next_after": page.get("bookmark") or None}


# What Pinterest Ads is for venxr (kit/describe.py): its levels, money unit and how list_objects lists them.
D.register(c, D.describe_answer(
    label="Pinterest Ads", color="#e60023", money="micros",
    paging={"cursor_out": "next_after", "cursor_in": "after"},
    levels=[{"key": "campaign", "label": "Campaign", "parent": None},
            {"key": "adset", "label": "Ad group", "parent": "campaign", "parent_field": "parent_id"},
            {"key": "ad", "label": "Ad", "parent": "adset", "parent_field": "parent_id"}],
    list_tool="list_objects",
    inputs={"account": "account_id", "level": "level", "parent": "parent_id", "statuses": "statuses", "cursor": "after"},
    items="items", status="status", active=["ACTIVE"]))


@c.tool(deadline_arg="deadline")
async def get_setup(ctx: Context, account_id: str, levels: list[str] | None = None,
                    campaign_ids: list[str] | None = None, adset_ids: list[str] | None = None,
                    ad_ids: list[str] | None = None, statuses: list[str] | None = None, max_ads: int = 5000,
                    deadline: float | None = None) -> dict[str, Any]:
    """Campaigns, ad groups (level adset) and ads as they are set up: status and summary status, objective, budgets
    and spend caps, bidding, run dates (account time zone), targeting (locations, languages, age, gender, devices,
    audiences, interests, keywords), frequency cap, each ad's destination URL, third-party tracking URLs, creative
    type and review status. The shared setup shape (kit/setup.py), for quality checks."""
    aid = c.allow(account_id)
    if not _ID.match(aid):
        raise ToolError(f"'{aid}' isn't a Pinterest ad account id (digits).")
    lv, want = S.levels_arg(levels), S.statuses_arg(statuses)
    cids, gids, aids = (_ids_arg(campaign_ids, "campaign"), _ids_arg(adset_ids, "ad group"),
                        _ids_arg(ad_ids, "ad"))
    base = {"entity_statuses": [w for s in sorted(want) for w in PIN_WANT[s]]}
    acct = await c.json("GET", f"{API}/ad_accounts/{aid}", headers=_auth())
    try:
        tz = ZoneInfo(str(acct.get("time_zone") or "UTC"))
    except (ValueError, KeyError):
        tz = ZoneInfo("UTC")
    camps: dict[str, dict[str, Any]] = {}
    # campaigns are read for every level: ad groups and ads are kept only under the campaigns kept
    for cp in await _listed(f"ad_accounts/{aid}/campaigns", base, "campaign_ids", cids):
        cbo = bool(cp.get("is_campaign_budget_optimization"))
        camps[str(cp.get("id"))] = S.obj(
            "campaign", id=cp.get("id"), name=cp.get("name"), status=S.shared_status(cp.get("status"), PIN_STATUS),
            delivery=str(cp.get("summary_status") or "").upper() or None, objective=cp.get("objective_type"),
            daily_budget=_micro(cp.get("daily_spend_cap")), lifetime_budget=_micro(cp.get("lifetime_spend_cap")),
            start=_when(cp.get("start_time"), tz), end=_when(cp.get("end_time"), tz),
            extra={"campaign_budget_optimization": cbo, "flexible_daily_budgets": cp.get("is_flexible_daily_budgets"),
                   "performance_plus": cp.get("is_performance_plus"),
                   "click_tracking_urls": list((cp.get("tracking_urls") or {}).get("click") or [])})
    groups: dict[str, dict[str, Any]] = {}
    group_raw: dict[str, dict[str, Any]] = {}
    if ("adset" in lv or "ad" in lv) and camps:
        params = {**base, "translate_interests_to_names": "true",
                  **({"campaign_ids": cids} if cids and gids and len(cids) <= 250 else {})}
        for ag in await _listed(f"ad_accounts/{aid}/ad_groups", params, "ad_group_ids" if gids else "campaign_ids",
                                gids or cids, keep=lambda x: str(x.get("campaign_id")) in camps):
            i, cid = str(ag.get("id")), str(ag.get("campaign_id"))
            group_raw[i] = ag
            t, btype = _targeting(ag.get("targeting_spec")), str(ag.get("budget_type") or "").upper()
            cap = ag.get("lifetime_frequency_cap")
            goal = ((ag.get("optimization_goal_metadata") or {}).get("conversion_tag_v3_goal_metadata") or {})
            groups[i] = S.obj(
                "adset", id=i, name=ag.get("name"), campaign_id=cid,
                status=S.shared_status(ag.get("status"), PIN_STATUS),
                delivery=str(ag.get("summary_status") or "").upper() or None,
                objective=camps[cid].get("objective"), optimization_goal=ag.get("billable_event"),
                bid_strategy=ag.get("bid_strategy_type"), bid_amount=_micro(ag.get("bid_in_micro_currency")),
                daily_budget=_micro(ag.get("budget_in_micro_currency")) if btype == "DAILY" else None,
                lifetime_budget=_micro(ag.get("budget_in_micro_currency")) if btype == "LIFETIME" else None,
                start=_when(ag.get("start_time"), tz), end=_when(ag.get("end_time"), tz),
                countries=t["countries"], regions=t["regions"], languages=t["languages"], age_min=t["age_min"],
                age_max=t["age_max"], genders=t["genders"], devices=t["devices"],
                placements=[str(ag.get("placement_group")).lower()] if ag.get("placement_group") else None,
                audiences=t["audiences"], excluded_audiences=t["excluded_audiences"],
                frequency_cap=isinstance(cap, int) and cap > 0,
                extra={"budget_type": btype or None, "interests": t["interests"], "keywords": t["keywords"],
                       "auto_targeting": ag.get("auto_targeting_enabled"), "pacing": ag.get("pacing_delivery_type"),
                       "conversion_event": goal.get("conversion_event"),
                       "click_tracking_urls": list((ag.get("tracking_urls") or {}).get("click") or [])})
    ads: list[dict[str, Any]] = []
    truncated = False
    if "ad" in lv and groups:
        cap = max(1, min(int(max_ads or 5000), 50000))
        key, ids = (("ad_ids", aids) if aids else ("ad_group_ids", gids) if gids else ("campaign_ids", cids))
        raw = await _listed(f"ad_accounts/{aid}/ads", base, key, ids, cap,
                            keep=lambda x: str(x.get("ad_group_id")) in groups)
        truncated = len(raw) > cap
        for ad in raw[:cap]:
            gid = str(ad.get("ad_group_id"))
            tr = ad.get("tracking_urls") or {}
            ads.append(S.obj(
                "ad", id=ad.get("id"), name=ad.get("name") or None, campaign_id=groups[gid]["campaign_id"],
                adset_id=gid, status=S.shared_status(ad.get("status"), PIN_STATUS),
                delivery=str(ad.get("summary_status") or "").upper() or None,
                review_status=REVIEW.get(str(ad.get("review_status") or "").upper()),
                format=str(ad.get("creative_type") or "").lower() or None, link_url=ad.get("destination_url"),
                tracking_template=ad.get("click_tracking_url") or (tr.get("click") or [None])[0],
                cta=ad.get("customizable_cta_type"),
                extra={"pin_id": _id(ad.get("pin_id")), "creative_type": ad.get("creative_type"),
                       "click_tracking_urls": list(tr.get("click") or []),
                       "impression_tracking_urls": list(tr.get("impression") or []),
                       "view_tracking_url": ad.get("view_tracking_url"),
                       "carousel_destination_urls": list(ad.get("carousel_destination_urls") or []),
                       "rejected_reasons": list(ad.get("rejected_reasons") or []),
                       "rejection_labels": list(ad.get("rejection_labels") or []),
                       "ios_deep_link": ad.get("ios_deep_link"), "android_deep_link": ad.get("android_deep_link"),
                       "lead_form": bool(ad.get("lead_form_id"))}))
    return S.setup_result("account_id", aid, currency=acct.get("currency"), labels=LABELS,
                          campaigns=list(camps.values()) if "campaign" in lv else [],
                          adsets=list(groups.values()) if "adset" in lv else [], ads=ads, truncated=truncated)


def main() -> None:
    c.run(8000)


if __name__ == "__main__":
    main()
