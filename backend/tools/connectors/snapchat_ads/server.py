"""Snapchat Ads connector (MCP server). Read-only.

Tools:
- list_accounts: the organizations this login belongs to and their ad accounts (/v1/me/organizations with
  with_ad_accounts=true), with currency, time zone and status
- run_report: performance by account, campaign, ad squad or ad over a date range (the Measurement stats
  endpoints), in venxr's shared column names. Snap answers synchronously.
- get_setup: campaigns, ad squads and ads (with their creatives) as they are set up, in the shared setup shape
  (kit/setup.py) for QC

venxr's levels in Snap's names: adset = ad squad. Campaign and ad rows come from the ad account's stats with
breakdown=campaign / ad; ad squad rows from each campaign's stats with breakdown=adsquad (Snap allows that
breakdown only on campaign stats). Report days are the ad account's own days: start and end times are sent as
midnight in the account's time zone. The person's Snap token arrives as X-Platform-Token.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import re
from datetime import date, datetime, timedelta
from datetime import time as dtime
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from kit import ApiError, Connector, Context, ToolError, current
from kit import describe as D
from kit import setup as S

BASE = os.getenv("SNAPCHAT_API_URL", "https://adsapi.snapchat.com").rstrip("/")
DAY_WINDOW = int(os.getenv("SNAPCHAT_DAY_WINDOW", "31"))      # days per by-day stats request
_ID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

c = Connector("snapchat_ads", "Snapchat Ads", account_key="account_id",
              instructions="Read-only access to Snapchat Ads: ad accounts and performance reports.")

# stats field -> shared column. Money fields are micro-currency in the ad account's currency.
METRICS = {"spend": "spend", "impressions": "impressions", "swipes": "clicks",
           "conversion_purchases": "conversions", "conversion_purchases_value": "conversion_value",
           "video_views": "video_views", "view_completion": "video_completions",
           "conversion_add_cart": "add_to_cart", "conversion_sign_ups": "sign_ups"}
_MICRO = {"spend", "conversion_purchases_value"}
_FLOAT = {"spend", "conversions", "conversion_value"}
FIELDS = ",".join(METRICS)
Stat = tuple[str, str | None, dict[str, Any]]      # (entity id, local day or None, stats)
_OK = (400, 401, 403, 404, 405, 406, 410, 422)      # read Snap's own error text for these


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {current().token}"}


def _url(path: str) -> str:
    return f"{BASE}/v1/{path.lstrip('/')}"


def _error(body: Any, status: int) -> str:
    """The most useful line from a Snap error body (top level or a failed sub request)."""
    if isinstance(body, dict):
        for k in ("display_message", "debug_message", "message", "error_description", "error"):
            if isinstance(body.get(k), str) and body[k].strip():
                return body[k].strip()[:300]
        for v in body.values():
            if isinstance(v, list):
                for item in v:
                    if isinstance(item, dict) and item.get("sub_request_error_reason"):
                        return str(item["sub_request_error_reason"])[:300]
    return f"HTTP {status}"


def _next(link: Any) -> str | None:
    """Snap's paging.next_link, followed only on the API's own host."""
    if not link:
        return None
    a, b = urlsplit(str(link)), urlsplit(BASE)
    if (a.scheme, a.netloc) != (b.scheme, b.netloc) or not a.path.startswith("/v1/"):
        raise ApiError("the API sent a next-page link to another host")
    return str(link)


async def _get(url: str, params: dict[str, str] | None = None, sem: asyncio.Semaphore | None = None) -> dict:
    async with sem or contextlib.nullcontext():
        r = await c.request("GET", url, params=params, headers=_headers(), ok=_OK)
    try:
        body = r.json() if r.content else {}
    except ValueError:
        if r.status_code >= 400:
            raise ApiError((r.text or "").strip()[:200] or f"HTTP {r.status_code}", r.status_code) from None
        raise ApiError("the API sent an answer that isn't JSON", r.status_code) from None
    if r.status_code >= 400 or str((body or {}).get("request_status", "")).upper() == "ERROR":
        msg = _error(body, r.status_code)
        if "E9001" in str(body) or "too large" in msg.lower():
            msg += " Ask for a shorter date range, without by_day, or a higher level."
        raise ApiError(msg, r.status_code)
    return body if isinstance(body, dict) else {}


async def _pages(url: str, params: dict[str, str], key: str, sem: asyncio.Semaphore | None = None,
                 max_pages: int = 200) -> list[dict[str, Any]]:
    """Every page of a list call; items are unwrapped from {sub_request_status, <key>: {...}}."""
    out: list[dict[str, Any]] = []
    nxt: str | None = url
    p: dict[str, str] | None = params
    for _ in range(max_pages):
        body = await _get(nxt, p, sem)
        for item in body.get(f"{key}s") or []:
            obj = item.get(key) if isinstance(item, dict) else None
            if isinstance(obj, dict) and obj.get("id"):
                out.append(obj)
        nxt, p = _next((body.get("paging") or {}).get("next_link")), None
        if not nxt:
            break
    else:
        S.cut(f"{key}s", len(out))
    return out


# ----------------------------------------------------------------------------- accounts
def _account(a: dict[str, Any], org: dict[str, Any]) -> dict[str, Any]:
    return {"id": str(a.get("id")), "name": a.get("name"), "currency": a.get("currency"),
            "timezone": a.get("timezone"), "status": a.get("status"), "type": a.get("type"),
            "organization_id": str(a.get("organization_id") or org.get("id") or "") or None,
            "organization_name": org.get("name")}


@c.tool()
async def list_accounts(ctx: Context) -> dict[str, Any]:
    """Every Snapchat ad account this login can reach, through the organizations it belongs to, with currency,
    time zone (report days follow it), status and organization."""
    orgs = await _pages(_url("me/organizations"), {"with_ad_accounts": "true"}, "organization")
    seen: dict[str, dict[str, Any]] = {}
    for org in orgs:
        for a in org.get("ad_accounts") or []:
            if isinstance(a, dict) and a.get("id"):
                seen.setdefault(str(a["id"]), _account(a, org))
    out = c.only_allowed(sorted(seen.values(), key=lambda a: (str(a.get("name") or ""), a["id"])))
    return {"accounts": out, "count": len(out)}


async def _with_details(acct: dict[str, Any], sem: asyncio.Semaphore) -> dict[str, Any]:
    """Name, currency and time zone from Snap when the caller didn't send them."""
    if acct.get("currency") and acct.get("name") and acct.get("timezone"):
        return acct
    body = await _get(_url(f"adaccounts/{acct['id']}"), None, sem)
    a = next((x.get("adaccount") for x in body.get("adaccounts") or [] if isinstance(x, dict)), None) or {}
    return {**acct, **{k: acct.get(k) or a.get(k) for k in ("name", "currency", "timezone")}}


# ----------------------------------------------------------------------------- report
def _zone(acct: dict[str, Any]) -> ZoneInfo:
    tz = str(acct.get("timezone") or "")
    try:
        return ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        raise ToolError(f"Ad account {acct['id']} has a time zone this connector doesn't know ({tz or 'none'}).") \
            from None


def _windows(tz: ZoneInfo, start: date, end: date, by_day: bool) -> list[tuple[str, str]]:
    """(start_time, end_time) at local midnight in the account's time zone; the end is the next day's midnight.
    By-day ranges go in windows of DAY_WINDOW days."""
    step = DAY_WINDOW if by_day else (end - start).days + 1
    out, d = [], start
    while d <= end:
        last = min(end, d + timedelta(days=step - 1))
        out.append((datetime.combine(d, dtime(), tz).isoformat(),
                    datetime.combine(last + timedelta(days=1), dtime(), tz).isoformat()))
        d = last + timedelta(days=1)
    return out


def _local_day(v: Any, tz: ZoneInfo) -> str | None:
    try:
        t = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (t.astimezone(tz) if t.tzinfo else t).date().isoformat()


def _stats(body: dict[str, Any], kind: str | None, tz: ZoneInfo) -> list[Stat]:
    """(entity id, local day or None, stats) from a TOTAL or DAY stats answer, with or without a breakdown."""
    out: list[Stat] = []
    for key, inner in (("total_stats", "total_stat"), ("timeseries_stats", "timeseries_stat")):
        for item in body.get(key) or []:
            if not isinstance(item, dict):
                continue
            if str(item.get("sub_request_status") or "SUCCESS").upper() != "SUCCESS":
                raise ApiError(str(item.get("sub_request_error_reason") or "a stats request failed"))
            st = item.get(inner) or {}
            ents = ((st.get("breakdown_stats") or {}).get(kind) or []) if kind else [st]
            for e in ents:
                if not isinstance(e, dict) or not e.get("id"):
                    continue
                if isinstance(e.get("timeseries"), list):
                    out += [(str(e["id"]), _local_day(t.get("start_time"), tz), t.get("stats") or {})
                            for t in e["timeseries"] if isinstance(t, dict)]
                else:
                    out.append((str(e["id"]), None, e.get("stats") or {}))
    return out


def _finalized(body: dict[str, Any]) -> str | None:
    st = next((x.get("total_stat") or x.get("timeseries_stat") for k in ("total_stats", "timeseries_stats")
               for x in body.get(k) or [] if isinstance(x, dict)), None) or {}
    return str(st["finalized_data_end_time"]) if st.get("finalized_data_end_time") else None


def _instant(v: str) -> datetime | None:
    try:
        t = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else None


async def _stats_rows(path: str, kind: str | None, tz: ZoneInfo, windows: list[tuple[str, str]], by_day: bool,
                      sem: asyncio.Semaphore, final: list[tuple[str, str]]) -> list[Stat]:
    out: list[Stat] = []
    for s, e in windows:
        params = {"granularity": "DAY" if by_day else "TOTAL", "fields": FIELDS, "start_time": s, "end_time": e}
        if kind:
            params.update(breakdown=kind, omit_empty="true", limit="200")
        nxt: str | None = _url(path)
        p: dict[str, str] | None = params
        for _ in range(500):
            body = await _get(nxt, p, sem)
            out += _stats(body, kind, tz)
            f = _finalized(body)
            if f:
                final.append((f, e))
            nxt, p = _next((body.get("paging") or {}).get("next_link")), None
            if not nxt:
                break
            if current().left() < 5:
                raise TimeoutError
    return out


def _num(col: str, field: str, v: Any) -> float | int:
    try:
        f = float(v)
    except (TypeError, ValueError):
        f = 0.0
    if field in _MICRO:
        f /= 1e6
    return round(f, 2) if col in _FLOAT else int(f)


async def _account_rows(acct: dict[str, Any], start: date, end: date, level: str, by_day: bool,
                        sem: asyncio.Semaphore, final: list[tuple[str, str]]) -> list[dict[str, Any]]:
    aid = acct["id"]
    tz = _zone(acct)
    wins = _windows(tz, start, end, by_day)
    try:
        if level == "account":
            raw = await _stats_rows(f"adaccounts/{aid}/stats", None, tz, wins, by_day, sem, final)
        elif level in ("campaign", "ad"):
            raw = await _stats_rows(f"adaccounts/{aid}/stats", level, tz, wins, by_day, sem, final)
        else:
            # ad squads: one call per campaign that had activity in the range
            active = await _stats_rows(f"adaccounts/{aid}/stats", "campaign", tz, _windows(tz, start, end, False),
                                       False, sem, final)
            parts = await asyncio.gather(*(_stats_rows(f"campaigns/{cid}/stats", "adsquad", tz, wins, by_day, sem,
                                                       final) for cid in sorted({x[0] for x in active})))
            raw = [x for p in parts for x in p]
        names = await _names(aid, level, sem)
    except ApiError as e:
        raise ApiError(f"account {aid}: {e}", e.status) from None
    rows = []
    for eid, day, stats in raw:
        row: dict[str, Any] = {"account_id": aid, "account_name": acct.get("name"), "currency": acct.get("currency")}
        if by_day:
            row["date"] = day
        if level != "account":
            row.update(names.get(eid) or _blank(level, eid))
        for field, col in METRICS.items():
            row[col] = _num(col, field, stats.get(field))
        rows.append(row)
    return rows


def _blank(level: str, eid: str) -> dict[str, Any]:
    """An entity Snap reported but the object lists didn't have (e.g. deleted): its id without a name."""
    return {f"{level}_id": eid, f"{level}_name": None}


async def _names(aid: str, level: str, sem: asyncio.Semaphore) -> dict[str, dict[str, Any]]:
    """id at this level -> campaign_*, adset_*, ad_* columns, walking ad -> ad squad -> campaign."""
    if level == "account":
        return {}
    lim = {"limit": "1000"}
    camps = {o["id"]: o for o in await _pages(_url(f"adaccounts/{aid}/campaigns"), lim, "campaign", sem)}
    squads = ({o["id"]: o for o in await _pages(_url(f"adaccounts/{aid}/adsquads"), lim, "adsquad", sem)}
              if level in ("adset", "ad") else {})
    ads = {o["id"]: o for o in await _pages(_url(f"adaccounts/{aid}/ads"), lim, "ad", sem)} if level == "ad" else {}

    def camp_cols(cid: Any) -> dict[str, Any]:
        x = camps.get(str(cid)) or {}
        return {"campaign_id": str(cid) if cid else None, "campaign_name": x.get("name"),
                "campaign_status": x.get("status")}

    def squad_cols(sid: Any) -> dict[str, Any]:
        x = squads.get(str(sid)) or {}
        return {**camp_cols(x.get("campaign_id")), "adset_id": str(sid) if sid else None,
                "adset_name": x.get("name"), "adset_status": x.get("status")}

    if level == "campaign":
        return {i: camp_cols(i) for i in camps}
    if level == "adset":
        return {i: squad_cols(i) for i in squads}
    return {i: {**squad_cols(x.get("ad_squad_id")), "ad_id": i, "ad_name": x.get("name"), "ad_status": x.get("status")}
            for i, x in ads.items()}


LEVELS = ("account", "campaign", "adset", "ad")


@c.tool(deadline_arg="deadline")
async def run_report(ctx: Context, accounts: list[dict], start_date: str, end_date: str, level: str = "campaign",
                     by_day: bool = False, wait_s: float = 40, deadline: float | None = None) -> dict[str, Any]:
    """Performance for up to 50 ad accounts (as list_accounts returned them) over a date range, optionally per day.
    Days are each ad account's own days (its time zone). level: account, campaign, adset (Snap ad squad) or ad.
    Columns use venxr's shared names: spend (account currency), impressions, clicks (swipe ups), conversions and
    conversion_value (attributed PURCHASE events and their value; Snap's default windows: 28-day swipe, 1-day view),
    plus video_views, video_completions, add_to_cart and sign_ups. Snap answers right away, so wait_s is not used."""
    accts: dict[str, dict[str, Any]] = {}
    for a in accounts or []:
        aid = c.allow(a.get("id"))
        if not _ID.match(aid):
            raise ToolError(f"'{aid}' isn't a Snapchat ad account id (a UUID).")
        accts.setdefault(aid, {**a, "id": aid})
    if not accts:
        raise ToolError("Which accounts? Pass accounts from list_accounts.")
    if len(accts) > 50:
        raise ToolError("Pass up to 50 accounts.")
    if level not in LEVELS:
        raise ToolError("level must be account, campaign, adset (ad squad) or ad.")
    for d in (start_date, end_date):
        if not _DATE.match(str(d)):
            raise ToolError(f"'{d}' isn't a YYYY-MM-DD date.")
    try:
        start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
    except ValueError:
        raise ToolError("start_date or end_date isn't a real date.") from None
    if start > end:
        raise ToolError("start_date is after end_date.")
    if start < date(2013, 1, 1):
        raise ToolError("Snapchat has no data before 2013-01-01.")
    sem = asyncio.Semaphore(5)                  # Snap allows about 10 requests a second per token
    final: list[tuple[str, str]] = []           # (finalized_data_end_time, end_time asked)

    async def one(a: dict[str, Any]) -> list[dict[str, Any]]:
        return await _account_rows(await _with_details(a, sem), start, end, level, by_day, sem, final)
    parts = await asyncio.gather(*(one(a) for a in accts.values()))
    rows = [r for p in parts for r in p]
    rows.sort(key=lambda r: tuple(str(r.get(k) or "") for k in ("account_id", "date", "campaign_id", "adset_id",
                                                                 "ad_id")))
    curs = sorted({str(r["currency"]) for r in rows if r.get("currency")} or
                  {str(a["currency"]) for a in accts.values() if a.get("currency")})
    if any(_pending(f, e) for f, e in final):
        current().notes.append("Snap finalizes numbers about 48 hours after each day ends in the account's time "
                               "zone, so the latest days may still change.")
    return c.rows_out(rows, status="done", currency=curs[0] if len(curs) == 1 else None, level=level)


def _pending(finalized: str, asked_end: str) -> bool:
    """True when Snap's finalized_data_end_time is before the end of the requested range."""
    f, e = _instant(finalized), _instant(asked_end)
    return bool(f and e and f < e)


# ----------------------------------------------------------------------------- setup (QC)
LABELS = {"campaign": "Campaign", "adset": "Ad set", "ad": "Ad"}
REVIEW = {"APPROVED": "APPROVED", "REJECTED": "REJECTED", "PENDING": "PENDING", "PENDING_REVIEW": "PENDING",
          "IN_REVIEW": "PENDING"}
GENDER = {"MALE": "men", "FEMALE": "women"}


def _micro(v: Any) -> float | None:
    try:
        return round(int(v) / 1_000_000, 2) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _age(v: Any) -> int | None:
    """Snap ages are numbers or strings; an open-ended max ("35+") is no upper limit."""
    try:
        return None if v in (None, "") or str(v).endswith("+") else int(v)
    except (TypeError, ValueError):
        return None


def _snap_status(x: dict[str, Any]) -> str | None:
    return S.shared_status(x.get("status"))


def _delivery(x: dict[str, Any]) -> str | None:
    """Snap's delivery_status is a list (["VALID"] or the reasons it can't deliver): the first reason, else VALID."""
    ds = [str(d).upper() for d in x.get("delivery_status") or [] if d]
    return next((d for d in ds if d != "VALID"), ds[0] if ds else None)


def _uuids(vals: list[str] | None, what: str) -> list[str]:
    out = [str(v).strip() for v in vals or []]
    bad = [v for v in out if not _ID.match(v)]
    if bad:
        raise ToolError(f"'{bad[0]}' isn't a Snapchat {what} id (a UUID).")
    return out


async def _under(parents: list[str], kind: str, aid: str, child: str, sem: asyncio.Semaphore) -> list[dict[str, Any]]:
    """Every <child> of the ad account, or only those under these parents (campaigns/{id}/adsquads, ...)."""
    lim = {"limit": "1000"}
    if not parents:
        return await _pages(_url(f"adaccounts/{aid}/{child}s"), lim, child, sem)
    parts = await asyncio.gather(*(_pages(_url(f"{kind}/{pid}/{child}s"), lim, child, sem) for pid in parents))
    return [x for p in parts for x in p]


def _squad_targeting(t: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {k: [] for k in ("countries", "regions", "cities", "languages", "devices", "audiences",
                                           "excluded_audiences", "interests")}
    for g in t.get("geos") or []:
        if str(g.get("operation") or "INCLUDE").upper() == "EXCLUDE":
            continue
        if g.get("country_code"):
            out["countries"].append(str(g["country_code"]).upper())
        out["regions"] += [str(r) for r in (g.get("region_id") or []) + (g.get("metro_id") or [])]
        out["cities"] += [str(r) for r in g.get("city_id") or []]
    genders, lo, hi = set(), [], []
    for d in t.get("demographics") or []:
        out["languages"] += [str(x) for x in d.get("languages") or []]
        if d.get("gender"):
            genders.add(str(d["gender"]).upper())
        if d.get("min_age") not in (None, ""):
            lo.append(_age(d["min_age"]))
        hi.append(_age(d.get("max_age")))
    out["genders"] = GENDER.get(next(iter(genders))) if len(genders) == 1 else "all"
    out["age_min"] = min((x for x in lo if x is not None), default=None)
    out["age_max"] = None if not hi or None in hi else max(hi)
    for d in t.get("devices") or []:
        if d.get("os_type"):
            out["devices"].append(str(d["os_type"]))
    for seg in t.get("segments") or []:
        ids = seg.get("segment_id") or []
        out["excluded_audiences" if str(seg.get("operation") or "").upper() == "EXCLUDE" else "audiences"] += [
            str(x) for x in (ids if isinstance(ids, list) else [ids])]
    for i in t.get("interests") or []:
        ids = i.get("category_id") or []
        out["interests"] += [str(x) for x in (ids if isinstance(ids, list) else [ids])]
    return out


def _placements(sq: dict[str, Any]) -> list[str]:
    p = sq.get("placement_v2") or {}
    if str(p.get("config") or "").upper() == "AUTOMATIC":
        return ["AUTOMATIC"]
    out = [str(x) for x in p.get("snapchat_positions") or []] + [str(x) for x in p.get("platforms") or []
                                                                   if str(x).upper() != "SNAPCHAT"]
    return out or ([str(sq["placement"])] if sq.get("placement") else [])


def _creative_link(cr: dict[str, Any]) -> str | None:
    for k in ("web_view_properties", "collection_properties", "deep_link_properties", "ad_to_lens_properties"):
        props = cr.get(k) or {}
        url = props.get("url") or (props.get("web_view_properties") or {}).get("url") or props.get(
            "web_view_fallback_url")
        if url:
            return str(url)
    return None


# One level of an ad account at a time, for picking objects: the account's own list (so nothing of another account
# can answer) and the item key holding the parent.
LIST = {"campaign": ("campaigns", "campaign", None), "adset": ("adsquads", "adsquad", "campaign_id"),
        "ad": ("ads", "ad", "ad_squad_id")}


@c.tool()
async def list_objects(ctx: Context, account_id: str, level: str, parent_id: str | None = None,
                       statuses: list[str] | None = None, after: str | None = None, limit: int = 100) -> dict[str, Any]:
    """One level of an ad account, one page at a time: campaigns, ad squads (level adset; parent_id: a campaign) or
    ads (level ad; parent_id: an ad squad). Each item: id, name, status (ACTIVE, PAUSED) and parent_id. statuses
    keeps only those. Pass next_after back as after (a page may hold no match while later pages do)."""
    aid = c.allow(account_id)
    if level not in LIST:
        raise ToolError("level must be campaign, adset (ad squad) or ad.")
    if parent_id is not None and level == "campaign":
        raise ToolError("Campaigns have no parent_id.")
    path, key, parent_key = LIST[level]
    body = await (_get(_next(after)) if after else
                  _get(_url(f"adaccounts/{aid}/{path}"), {"limit": str(max(50, min(int(limit), 1000)))}))
    want = {str(v).upper() for v in statuses or []}
    items = []
    for row in body.get(f"{key}s") or []:
        o = row.get(key) if isinstance(row, dict) else None
        if not isinstance(o, dict) or not o.get("id"):
            continue
        par = str(o.get(parent_key) or "") or None if parent_key else None
        st = str(o.get("status") or "").upper()
        if (parent_id and par != str(parent_id)) or (want and st not in want):
            continue
        items.append({"id": str(o["id"]), "name": o.get("name") or "", "status": st, "parent_id": par})
    return {"account_id": aid, "level": level, "items": items,
            "next_after": _next((body.get("paging") or {}).get("next_link"))}


# What Snapchat Ads is for venxr (kit/describe.py): its levels, money unit and how list_objects lists them.
D.register(c, D.describe_answer(
    label="Snapchat Ads", color="#c6a700", money="micros",
    paging={"cursor_out": "next_after", "cursor_in": "after"},
    levels=[{"key": "campaign", "label": "Campaign", "parent": None},
            {"key": "adset", "label": "Ad squad", "parent": "campaign", "parent_field": "parent_id"},
            {"key": "ad", "label": "Ad", "parent": "adset", "parent_field": "parent_id"}],
    list_tool="list_objects",
    inputs={"account": "account_id", "level": "level", "parent": "parent_id", "statuses": "statuses", "cursor": "after"},
    items="items", status="status", active=["ACTIVE"]))


@c.tool(deadline_arg="deadline")
async def get_setup(ctx: Context, account_id: str, levels: list[str] | None = None,
                    campaign_ids: list[str] | None = None, adset_ids: list[str] | None = None,
                    ad_ids: list[str] | None = None, statuses: list[str] | None = None, max_ads: int = 5000,
                    deadline: float | None = None) -> dict[str, Any]:
    """Campaigns, ad squads (level adset; Ads Manager's ad sets) and ads as they are set up: status and delivery
    status, objective, budgets and spend caps, flight dates, bid and optimization goal, placements, targeting
    (countries, regions, ages, genders, languages, devices, audience segments) and each ad's review status with its
    creative's headline, brand name, call to action and web view URL. The shared setup shape (kit/setup.py), for
    quality checks."""
    aid = c.allow(account_id)
    if not _ID.match(aid):
        raise ToolError(f"'{aid}' isn't a Snapchat ad account id (a UUID).")
    lv, want = S.levels_arg(levels), S.statuses_arg(statuses)
    want_c, want_s, want_a = (set(_uuids(campaign_ids, "campaign")), set(_uuids(adset_ids, "ad squad")),
                              set(_uuids(ad_ids, "ad")))
    sem = asyncio.Semaphore(5)
    acct = await _with_details({"id": aid}, sem)
    camps: dict[str, dict[str, Any]] = {}
    for x in await _pages(_url(f"adaccounts/{aid}/campaigns"), {"limit": "1000"}, "campaign", sem):
        if (want_c and x["id"] not in want_c) or not S.keep(_snap_status(x), want):
            continue
        ov2 = (x.get("objective_v2_properties") or {}).get("objective_v2_type")
        camps[x["id"]] = S.obj(
            "campaign", id=x["id"], name=x.get("name"), status=_snap_status(x), delivery=_delivery(x),
            objective=ov2 or x.get("objective"), daily_budget=_micro(x.get("daily_budget_micro")),
            lifetime_budget=_micro(x.get("lifetime_spend_cap_micro")), start=x.get("start_time"),
            end=x.get("end_time"),
            extra={"buy_model": x.get("buy_model"), "legacy_objective": x.get("objective"),
                   "delivery_status": x.get("delivery_status") or []})
    squads: dict[str, dict[str, Any]] = {}
    if ("adset" in lv or "ad" in lv) and camps:
        raw = await _under(sorted(want_c & set(camps)), "campaigns", aid, "adsquad", sem)
        for x in raw:
            cid = str(x.get("campaign_id"))
            if cid not in camps or (want_s and x["id"] not in want_s) or not S.keep(_snap_status(x), want):
                continue
            t = _squad_targeting(x.get("targeting") or {})
            caps = (x.get("cap_and_exclusion_config") or {}).get("frequency_cap_config")
            squads[x["id"]] = S.obj(
                "adset", id=x["id"], name=x.get("name"), campaign_id=cid, status=_snap_status(x),
                delivery=_delivery(x), objective=camps[cid].get("objective"),
                optimization_goal=x.get("optimization_goal"), bid_strategy=x.get("bid_strategy"),
                bid_amount=_micro(x.get("bid_micro")), daily_budget=_micro(x.get("daily_budget_micro")),
                lifetime_budget=_micro(x.get("lifetime_budget_micro")), start=x.get("start_time"),
                end=x.get("end_time"), countries=t["countries"], regions=t["regions"], cities=t["cities"],
                languages=t["languages"], age_min=t["age_min"], age_max=t["age_max"], genders=t["genders"],
                devices=t["devices"], placements=_placements(x), audiences=t["audiences"],
                excluded_audiences=t["excluded_audiences"],
                frequency_cap=bool(caps or x.get("frequency_cap_max_impressions")),
                extra={"billing_event": x.get("billing_event"), "pacing_type": x.get("pacing_type"),
                       "delivery_constraint": x.get("delivery_constraint"), "pixel_id": x.get("pixel_id"),
                       "interests": t["interests"], "roas_target": _micro(x.get("roas_value_micro")),
                       "targeting_expansion": (x.get("targeting") or {}).get("enable_targeting_expansion"),
                       "delivery_status": x.get("delivery_status") or []})
    ads: list[dict[str, Any]] = []
    truncated = False
    if "ad" in lv and squads:
        cap = max(1, min(int(max_ads or 5000), 50000))
        if want_s:
            raw = await _under(sorted(want_s & set(squads)), "adsquads", aid, "ad", sem)
        else:
            raw = await _under(sorted(want_c & set(camps)), "campaigns", aid, "ad", sem)
        raw = [x for x in raw if str(x.get("ad_squad_id")) in squads and (not want_a or x["id"] in want_a)
               and S.keep(_snap_status(x), want)]
        truncated, raw = len(raw) > cap, raw[:cap]
        creatives = {o["id"]: o for o in await _pages(_url(f"adaccounts/{aid}/creatives"), {"limit": "1000"},
                                                      "creative", sem)} if raw else {}
        for x in raw:
            sid = str(x["ad_squad_id"])
            cr = creatives.get(str(x.get("creative_id") or "")) or {}
            ads.append(S.obj(
                "ad", id=x["id"], name=x.get("name"), campaign_id=squads[sid]["campaign_id"], adset_id=sid,
                status=_snap_status(x), delivery=_delivery(x),
                review_status=REVIEW.get(str(x.get("review_status") or "").upper()),
                format=str(x.get("type") or cr.get("type") or "").lower() or None, headline=cr.get("headline"),
                cta=cr.get("call_to_action"), link_url=_creative_link(cr),
                url_parameters=cr.get("url_macro_parameters"),
                extra={"creative_id": x.get("creative_id"), "creative_type": cr.get("type"),
                       "brand_name": cr.get("brand_name"),
                       "deep_link_url": (cr.get("deep_link_properties") or {}).get("deep_link_uri"),
                       "review_status_reasons": x.get("review_status_reasons") or [],
                       "delivery_status": x.get("delivery_status") or []}))
    return S.setup_result("account_id", aid, currency=acct.get("currency"), labels=LABELS,
                          campaigns=list(camps.values()) if "campaign" in lv else [],
                          adsets=list(squads.values()) if "adset" in lv else [], ads=ads, truncated=truncated)


def main() -> None:
    c.run(8000)


if __name__ == "__main__":
    main()
