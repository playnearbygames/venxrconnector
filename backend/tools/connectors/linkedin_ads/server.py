"""LinkedIn Ads connector (MCP server). Read-only.

Tools:
- list_accounts: the ad accounts this login can read (adAccounts search), with currency and status
- run_report: performance by account, campaign group, campaign or creative over a date range (adAnalytics,
  analytics finder), in venxr's shared column names. LinkedIn answers synchronously.
- get_setup: campaign groups, campaigns and creatives as they are set up, in the shared setup shape (kit/setup.py)
  for QC

venxr's levels in LinkedIn's names: campaign = campaign group, adset = campaign, ad = creative.
Every call is a versioned REST call (LinkedIn-Version) in Rest.li 2.0 syntax: URNs inside List(...) are
URL-encoded, the List( , ) syntax itself is not. The person's LinkedIn token arrives as X-Platform-Token.
"""
from __future__ import annotations

import asyncio
import os
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

from kit import ApiError, Connector, Context, ToolError, current
from kit import describe as D
from kit import setup as S

BASE = os.getenv("LINKEDIN_API_BASE", "https://api.linkedin.com/rest").rstrip("/")
VERSION = os.getenv("LINKEDIN_API_VERSION", "202610")
MAX_ELEMENTS = int(os.getenv("LINKEDIN_MAX_ELEMENTS", "15000"))   # adAnalytics answers at most this many rows
_ID = re.compile(r"^\d{1,20}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

c = Connector("linkedin_ads", "LinkedIn Ads", account_key="account_id",
              instructions="Read-only access to LinkedIn Ads: ad accounts and performance reports.")

# venxr level -> adAnalytics pivot and the URN type LinkedIn returns in pivotValues
PIVOT = {"account": ("ACCOUNT", "sponsoredAccount"), "campaign": ("CAMPAIGN_GROUP", "sponsoredCampaignGroup"),
         "adset": ("CAMPAIGN", "sponsoredCampaign"), "ad": ("CREATIVE", "sponsoredCreative")}
# adAnalytics metric -> shared column (spend and conversion_value are in the account's currency)
METRICS = {"costInLocalCurrency": "spend", "impressions": "impressions", "clicks": "clicks",
           "externalWebsiteConversions": "conversions", "conversionValueInLocalCurrency": "conversion_value",
           "costInUsd": "spend_usd", "landingPageClicks": "landing_page_clicks",
           "externalWebsitePostClickConversions": "post_click_conversions",
           "externalWebsitePostViewConversions": "post_view_conversions", "oneClickLeads": "leads",
           "videoViews": "video_views", "totalEngagements": "engagements"}
_FLOAT = {"spend", "conversions", "conversion_value", "spend_usd", "post_click_conversions", "post_view_conversions"}
FIELDS = ",".join(["dateRange", "pivotValues", *METRICS])


def _headers(method: str | None = None) -> dict[str, str]:
    h = {"Authorization": f"Bearer {current().token}", "LinkedIn-Version": VERSION,
         "X-Restli-Protocol-Version": "2.0.0"}
    if method:
        h["X-RestLi-Method"] = method
    return h


def _urn(kind: str, i: Any) -> str:
    return f"urn:li:{kind}:{i}"


def _enc(v: str) -> str:
    """One value inside a Rest.li 2.0 query (URN colons become %3A)."""
    return quote(str(v), safe="")


def _url(path: str, **params: str) -> str:
    """Query strings are built by hand: Rest.li 2.0 List(...) and (a:b) syntax must reach LinkedIn unencoded."""
    q = "&".join(f"{k}={v}" for k, v in params.items())
    return f"{BASE}/{path.lstrip('/')}" + (f"?{q}" if q else "")


def _tail(urn: Any) -> str:
    return str(urn or "").rsplit(":", 1)[-1]


# ----------------------------------------------------------------------------- accounts
def _account(a: dict[str, Any]) -> dict[str, Any]:
    return {"id": str(a.get("id")), "name": a.get("name"), "currency": a.get("currency"), "timezone": None,
            "status": a.get("status"), "type": a.get("type"), "test": bool(a.get("test"))}


@c.tool()
async def list_accounts(ctx: Context) -> dict[str, Any]:
    """Every LinkedIn ad account this login can read, with its currency, status and type. LinkedIn accounts
    have no time zone of their own: report days are UTC."""
    out: list[dict[str, Any]] = []
    tok = None
    for _ in range(50):
        params = {"q": "search", "pageSize": "1000", **({"pageToken": _enc(tok)} if tok else {})}
        page = await c.json("GET", _url("adAccounts", **params), headers=_headers())
        out += [_account(a) for a in page.get("elements") or [] if a.get("id") is not None]
        tok = (page.get("metadata") or {}).get("nextPageToken")
        if not tok:
            break
    out = c.only_allowed(sorted(out, key=lambda a: (str(a.get("name") or ""), a["id"])))
    return {"accounts": out, "count": len(out)}


# ----------------------------------------------------------------------------- names (batch lookups per account)
async def _batch(aid: str, kind: str, ids: list[str]) -> dict[str, dict[str, Any]]:
    """Campaign groups, campaigns or creatives of one account by id, 50 per call. Unknown ids are left out."""
    out: dict[str, dict[str, Any]] = {}
    for k in range(0, len(ids), 50):
        chunk = ids[k:k + 50]
        if kind == "creatives":     # creatives are keyed by URN and need the BATCH_GET method header
            keys = ",".join(_enc(_urn("sponsoredCreative", i)) for i in chunk)
            body = await c.json("GET", _url(f"adAccounts/{aid}/creatives", ids=f"List({keys})"),
                                headers=_headers("BATCH_GET"))
        else:
            body = await c.json("GET", _url(f"adAccounts/{aid}/{kind}", ids=f"List({','.join(chunk)})"),
                                headers=_headers())
        for key, v in (body.get("results") or {}).items():
            if isinstance(v, dict):
                out[_tail(key)] = v
    return out


async def _names(aid: str, level: str, ids: set[str]) -> dict[str, dict[str, Any]]:
    """id at this level -> {campaign_*, adset_*, ad_*} columns, walking creative -> campaign -> campaign group."""
    if level == "account" or not ids:
        return {}
    creatives = await _batch(aid, "creatives", sorted(ids)) if level == "ad" else {}
    camp_ids = sorted(ids) if level == "adset" else sorted({_tail(v.get("campaign")) for v in creatives.values()
                                                            if v.get("campaign")})
    camps = await _batch(aid, "adCampaigns", camp_ids) if level in ("adset", "ad") else {}
    group_ids = sorted(ids) if level == "campaign" else sorted({_tail(v.get("campaignGroup")) for v in camps.values()
                                                                 if v.get("campaignGroup")})
    groups = await _batch(aid, "adCampaignGroups", group_ids)

    def group_cols(gid: str) -> dict[str, Any]:
        g = groups.get(gid) or {}
        return {"campaign_id": gid or None, "campaign_name": g.get("name"), "campaign_status": g.get("status")}

    def camp_cols(cid: str) -> dict[str, Any]:
        x = camps.get(cid) or {}
        return {**group_cols(_tail(x.get("campaignGroup"))), "adset_id": cid or None, "adset_name": x.get("name"),
                "adset_status": x.get("status")}

    out: dict[str, dict[str, Any]] = {}
    for i in ids:
        if level == "campaign":
            out[i] = group_cols(i)
        elif level == "adset":
            out[i] = camp_cols(i)
        else:
            cr = creatives.get(i) or {}
            out[i] = {**camp_cols(_tail(cr.get("campaign"))), "ad_id": i, "ad_name": cr.get("name") or "",
                      "ad_status": cr.get("intendedStatus")}
    return out


# ----------------------------------------------------------------------------- report
def _range(start: date, end: date) -> str:
    return (f"(start:(year:{start.year},month:{start.month},day:{start.day}),"
            f"end:(year:{end.year},month:{end.month},day:{end.day}))")


def _day(d: Any) -> str | None:
    try:
        return date(int(d["year"]), int(d["month"]), int(d["day"])).isoformat()
    except (TypeError, KeyError, ValueError):
        return None


def _num(name: str, v: Any) -> float | int:
    try:
        f = float(v)
    except (TypeError, ValueError):
        f = 0.0
    return round(f, 2 if name in ("spend", "conversion_value", "spend_usd") else 4) if name in _FLOAT else int(f)


async def _account_rows(acct: dict[str, Any], start: date, end: date, level: str,
                        by_day: bool) -> list[dict[str, Any]]:
    aid = acct["id"]
    pivot, kind = PIVOT[level]
    url = _url("adAnalytics", q="analytics", pivot=pivot, timeGranularity="DAILY" if by_day else "ALL",
               dateRange=_range(start, end), accounts=f"List({_enc(_urn('sponsoredAccount', aid))})", fields=FIELDS)
    try:
        body = await c.json("GET", url, headers=_headers())
        els = [e for e in body.get("elements") or [] if isinstance(e, dict)]
        if len(els) >= MAX_ELEMENTS:
            raise ToolError(f"LinkedIn returns at most {MAX_ELEMENTS} rows per account and account {aid} reached "
                            "that. Ask for a shorter date range, without by_day, or a higher level.")
        keyed = []
        for e in els:
            urn = next((v for v in e.get("pivotValues") or [] if str(v).startswith(f"urn:li:{kind}:")), None)
            if urn:
                keyed.append((_tail(urn), e))
        names = await _names(aid, level, {k for k, _ in keyed})
    except ApiError as e:
        raise ApiError(f"account {aid}: {e}", e.status) from None
    rows = []
    for key, e in keyed:
        row: dict[str, Any] = {"account_id": aid, "account_name": acct.get("name"), "currency": acct.get("currency")}
        if by_day:
            row["date"] = _day((e.get("dateRange") or {}).get("start"))
        row.update(names.get(key) or {})
        for metric, col in METRICS.items():
            row[col] = _num(col, e.get(metric))
        rows.append(row)
    return rows


async def _with_details(acct: dict[str, Any]) -> dict[str, Any]:
    """Name and currency from LinkedIn when the caller didn't send them."""
    if acct.get("currency") and acct.get("name"):
        return acct
    a = await c.json("GET", _url(f"adAccounts/{acct['id']}"), headers=_headers())
    return {**acct, "name": acct.get("name") or a.get("name"), "currency": acct.get("currency") or a.get("currency")}


@c.tool(deadline_arg="deadline")
async def run_report(ctx: Context, accounts: list[dict], start_date: str, end_date: str, level: str = "campaign",
                     by_day: bool = False, wait_s: float = 40, deadline: float | None = None) -> dict[str, Any]:
    """Performance for up to 50 ad accounts (as list_accounts returned them) over a date range, optionally per day
    (UTC days). level: account, campaign (LinkedIn campaign group), adset (LinkedIn campaign) or ad (creative).
    Columns use venxr's shared names: spend (account currency), impressions, clicks, conversions (website
    conversions), conversion_value, plus spend_usd, landing_page_clicks, leads, video_views, engagements and
    post_click / post_view conversions. LinkedIn answers right away, so wait_s is not used."""
    accts: dict[str, dict[str, Any]] = {}
    for a in accounts or []:
        aid = c.allow(a.get("id"))
        if not _ID.match(aid):
            raise ToolError(f"'{aid}' isn't a LinkedIn ad account id (digits).")
        accts.setdefault(aid, {**a, "id": aid})
    if not accts:
        raise ToolError("Which accounts? Pass accounts from list_accounts.")
    if len(accts) > 50:
        raise ToolError("Pass up to 50 accounts.")
    if level not in PIVOT:
        raise ToolError("level must be account, campaign (campaign group), adset (campaign) or ad (creative).")
    for d in (start_date, end_date):
        if not _DATE.match(str(d)):
            raise ToolError(f"'{d}' isn't a YYYY-MM-DD date.")
    try:
        start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
    except ValueError:
        raise ToolError("start_date or end_date isn't a real date.") from None
    if start > end:
        raise ToolError("start_date is after end_date.")
    sem = asyncio.Semaphore(4)

    async def one(a: dict[str, Any]) -> list[dict[str, Any]]:
        async with sem:
            return await _account_rows(await _with_details(a), start, end, level, by_day)
    parts = await asyncio.gather(*(one(a) for a in accts.values()))
    rows = [r for p in parts for r in p]
    rows.sort(key=lambda r: tuple(str(r.get(k) or "") for k in ("account_id", "date", "campaign_id", "adset_id",
                                                                 "ad_id")))
    curs = sorted({str(r["currency"]) for r in rows if r.get("currency")} or
                  {str(a["currency"]) for a in accts.values() if a.get("currency")})
    if not by_day and start < date.today() - timedelta(days=180):
        current().notes.append("LinkedIn rounds a range that starts more than about six months ago to whole "
                               "months, so these totals may cover whole months.")
    return c.rows_out(rows, status="done", currency=curs[0] if len(curs) == 1 else None, level=level)


# ----------------------------------------------------------------------------- setup (QC)
LABELS = {"campaign": "Campaign group", "adset": "Campaign", "ad": "Ad"}
SETUP_POSTS = int(os.getenv("LINKEDIN_SETUP_POSTS", "1000"))        # at most this many posts read for ad content
SETUP_TRACKING = int(os.getenv("LINKEDIN_SETUP_TRACKING", "1000"))  # at most this many campaigns' URL parameters
LI_STATUS = {"CANCELLED": "REMOVED", "PENDING_DELETION": "REMOVED"}
_GONE = ["ARCHIVED", "CANCELED", "PENDING_DELETION", "REMOVED"]
# shared status -> LinkedIn's own words, per object (search filters reject words an object doesn't have)
LI_WANT = {"group": {"ACTIVE": ["ACTIVE"], "PAUSED": ["PAUSED"], "DRAFT": ["DRAFT"], "REMOVED": _GONE},
           "campaign": {"ACTIVE": ["ACTIVE"], "PAUSED": ["PAUSED"], "DRAFT": ["DRAFT"], "REMOVED": _GONE + ["COMPLETED"]},
           "creative": {"ACTIVE": ["ACTIVE"], "PAUSED": ["PAUSED"], "DRAFT": ["DRAFT"], "REMOVED": _GONE}}
REVIEW = {"APPROVED": "APPROVED", "PENDING": "PENDING", "NEEDS_REVIEW": "PENDING", "REJECTED": "REJECTED"}
FACET = "urn:li:adTargetingFacet:"
_AGE = re.compile(r"\((\d+),(\d+)\)")


def _ids_arg(vals: list[str] | None, what: str) -> list[str]:
    out = [_tail(v).strip() for v in vals or []]
    for v in out:
        if not _ID.match(v):
            raise ToolError(f"'{v}' isn't a valid LinkedIn {what} id.")
    return out


def _vals(kind: str, ids: list[str]) -> list[str]:
    return [_enc(_urn(kind, i)) for i in ids]


def _crit(**crit: list[str]) -> str:
    """A Rest.li 2.0 search expression: (status:(values:List(A,B)),id:(values:List(...)))."""
    return "(" + ",".join(f"{k}:(values:List({','.join(v)}))" for k, v in crit.items() if v) + ")"


async def _finder(path: str, params: dict[str, str], method: str | None = None, cap: int | None = None,
                  keep: Any = None) -> list[dict[str, Any]]:
    """Every element of a cursor-paged search / criteria finder that `keep` accepts (stops once more than `cap`)."""
    out: list[dict[str, Any]] = []
    tok = None
    for _ in range(200):
        page = await c.json("GET", _url(path, **params, **({"pageToken": _enc(tok)} if tok else {})),
                            headers=_headers(method))
        out += [e for e in page.get("elements") or [] if isinstance(e, dict) and (keep is None or keep(e))]
        tok = (page.get("metadata") or {}).get("nextPageToken")
        if not tok or (cap is not None and len(out) > cap):
            return out
    S.cut(path.rsplit("/", 1)[-1], len(out))
    return out


def _money(v: Any) -> float | None:
    v = v.get("amount") if isinstance(v, dict) else v
    try:
        return round(float(v), 2) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _day_ms(ms: Any, exclusive: bool = False) -> str | None:
    """runSchedule epoch ms -> UTC date (end is exclusive: the last day is the one before it)."""
    try:
        t = datetime.fromtimestamp((int(ms) - (1 if exclusive else 0)) / 1000, tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    return t.date().isoformat()


def _serving(st: Any) -> str | None:
    st = [str(x).upper() for x in st or []]
    holds = [x for x in st if x not in ("RUNNABLE", "STOPPED")]
    return (holds or st or [None])[0]


def _bid(otype: Any) -> str | None:
    o = str(otype or "").upper()
    if not o:
        return None
    if o in ("NONE", "ENHANCED_CONVERSION"):
        return "MANUAL"
    return "COST_CAP" if o.startswith("CAP_COST") else "TARGET_COST" if o.startswith("TARGET_COST") else (
        "MAXIMUM_DELIVERY" if o.startswith("MAX_") else o)


def _facets(tc: Any) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """targetingCriteria -> ({facet: values} included, {facet: values} excluded), facet names without the URN prefix."""
    inc: dict[str, list[str]] = {}
    exc: dict[str, list[str]] = {}
    tc = tc if isinstance(tc, dict) else {}
    for clause in (tc.get("include") or {}).get("and") or []:
        for f, vals in ((clause or {}).get("or") or {}).items():
            inc.setdefault(str(f).removeprefix(FACET), []).extend(str(v) for v in vals or [])
    for f, vals in ((tc.get("exclude") or {}).get("or") or {}).items():
        exc.setdefault(str(f).removeprefix(FACET), []).extend(str(v) for v in vals or [])
    return inc, exc


async def _geo_names(urns: set[str]) -> dict[str, str]:
    """urn:li:geo:<id> -> its name (100 per call). Best effort: an unknown or unreadable one keeps its URN."""
    ids = sorted({_tail(u) for u in urns if _tail(u).isdigit()})
    out: dict[str, str] = {}

    async def part(k: int) -> None:
        body = await c.json("GET", _url("geo", ids=f"List({','.join(ids[k:k + 100])})"), headers=_headers())
        for key, v in (body.get("results") or {}).items():
            name = ((v or {}).get("defaultLocalizedName") or {}).get("value")
            if name:
                out[f"urn:li:geo:{_tail(key)}"] = str(name)
    try:
        await S.bounded(range(0, len(ids), 100), part, 5)
    except ApiError as e:
        current().notes.append(f"Location names couldn't be read ({e}); locations are shown as LinkedIn ids.")
    return out


async def _posts(refs: list[str]) -> dict[str, dict[str, Any]]:
    """Posts (shares / ugcPosts) behind sponsored-content creatives, 50 per call, at most SETUP_POSTS of them."""
    refs = sorted({r for r in refs if r.startswith(("urn:li:share:", "urn:li:ugcPost:"))})
    if len(refs) > SETUP_POSTS:
        current().notes.append(f"Read the post content of the first {SETUP_POSTS} of {len(refs)} ads only; the "
                               "others have no landing page, headline or text here.")
        refs = refs[:SETUP_POSTS]
    out: dict[str, dict[str, Any]] = {}

    async def part(k: int) -> None:
        keys = ",".join(_enc(r) for r in refs[k:k + 50])
        body = await c.json("GET", _url("posts", ids=f"List({keys})"), headers=_headers("BATCH_GET"))
        out.update({str(key): v for key, v in (body.get("results") or {}).items() if isinstance(v, dict)})
    try:
        await S.bounded(range(0, len(refs), 50), part, 5)
    except ApiError as e:
        current().notes.append(f"Ad posts couldn't be read ({e}); ads that point to a post have no landing page, "
                               "headline or text here.")
    return out


def _params(t: dict[str, Any]) -> list[tuple[str, str]]:
    """adTrackingParameters -> (key, value) pairs; dynamic values written as {CAMPAIGN_NAME} etc."""
    out = [(str(k), "{" + str(v) + "}") for k, v in (t.get("dynamicValueParameters") or {}).items()]
    return out + [(str(k), str(v)) for k, v in (t.get("customValueParameters") or {}).items()]


async def _tracking(aid: str, camp_ids: list[str]) -> tuple[dict[str, str], set[str]]:
    """campaign id -> its URL tracking parameters (account ones, then the campaign's own) as a query string.
    One call for the account plus one per campaign (at most SETUP_TRACKING campaigns)."""
    async def one(key: str) -> list[tuple[str, str]]:
        r = await c.request("GET", _url(f"adTrackingParameters/(adEntity:({key}))"), headers=_headers(), ok=(404,))
        return [] if r.status_code == 404 or not r.content else _params(r.json())
    if len(camp_ids) > SETUP_TRACKING:
        current().notes.append(f"Read the URL tracking parameters of the first {SETUP_TRACKING} of {len(camp_ids)} "
                               "campaigns only.")
        camp_ids = camp_ids[:SETUP_TRACKING]
    read = set(camp_ids)                          # the campaigns whose parameters were read (an ad of any other has an unknown suffix)
    sem = asyncio.Semaphore(5)

    async def camp(i: str) -> tuple[str, list[tuple[str, str]]]:
        async with sem:
            return i, await one(f"sponsoredCampaign:{_enc(_urn('sponsoredCampaign', i))}")
    try:
        acct = await one(f"sponsoredAccount:{_enc(_urn('sponsoredAccount', aid))}")
        got = await asyncio.gather(*(camp(i) for i in camp_ids))
    except ApiError as e:
        current().notes.append(f"URL tracking parameters couldn't be read ({e}).")
        return {}, set()
    out = {}
    for i, own in got:
        merged = dict(acct)
        merged.update(own)
        if merged:
            out[i] = "&".join(f"{k}={v}" for k, v in merged.items())
    return out, read


def _content(cr: dict[str, Any], posts: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """format, headline, body, cta, link_url and the carousel's landing pages of one creative."""
    ct = cr.get("content") or {}
    cta = (cr.get("leadgenCallToAction") or {}).get("label")
    if isinstance(ct.get("textAd"), dict):
        t = ct["textAd"]
        return {"format": "text_ad", "headline": t.get("headline"), "body": t.get("description"), "cta": cta,
                "link_url": t.get("landingPage"), "pages": []}
    if isinstance(ct.get("spotlight"), dict):
        t = ct["spotlight"]
        return {"format": "spotlight", "headline": t.get("headline"), "body": t.get("description"),
                "cta": t.get("callToAction") or cta, "link_url": t.get("landingPage"), "pages": []}
    ref = str(ct.get("reference") or "")
    if not ref:
        kind = next((k for k in ct if k != "reference"), None)
        return {"format": str(kind).lower() if kind else None, "cta": cta, "pages": []}
    p = posts.get(ref) or {}
    pc = p.get("content") or {}
    art, media = pc.get("article") or {}, pc.get("media") or {}
    pages = [str(x.get("landingPage")) for x in (pc.get("carousel") or {}).get("cards") or []
             if isinstance(x, dict) and x.get("landingPage")]
    mid = str(media.get("id") or "")
    fmt = ("message" if ref.startswith("urn:li:adInMailContent:") else "carousel" if "carousel" in pc else
           "article" if art else "video" if ":video:" in mid else "document" if ":document:" in mid else
           "image" if mid or "multiImage" in pc else "post")
    return {"format": fmt, "headline": art.get("title") or media.get("title"), "body": p.get("commentary"),
            "cta": p.get("contentCallToActionLabel") or cta,
            "link_url": p.get("contentLandingPage") or art.get("source") or (pages or [None])[0], "pages": pages}


_WORD = re.compile(r"^[A-Z_]{1,40}$")


@c.tool()
async def list_objects(ctx: Context, account_id: str, level: str, parent_id: str | None = None,
                       statuses: list[str] | None = None, after: str | None = None, limit: int = 100) -> dict[str, Any]:
    """One level of an ad account, one page at a time: campaign groups (level campaign), campaigns (level adset;
    parent_id: a campaign group) or creatives (level ad; parent_id: a campaign). Each item: id, name, status
    (LinkedIn's own word: ACTIVE, PAUSED, ARCHIVED, DRAFT, ...) and parent_id. statuses keeps only those (default
    ACTIVE and PAUSED). Pass next_after back as after."""
    aid = c.allow(account_id)
    if level not in ("campaign", "adset", "ad"):
        raise ToolError("level must be campaign (campaign group), adset (campaign) or ad (creative).")
    words = [str(v).upper() for v in statuses or ["ACTIVE", "PAUSED"]]
    if any(not _WORD.match(w) for w in words):
        raise ToolError("statuses are LinkedIn's words, such as ACTIVE or PAUSED.")
    if parent_id is not None and level == "campaign":
        raise ToolError("Campaign groups have no parent_id.")
    parent = _ids_arg([parent_id], "parent")[0] if parent_id else None
    tok = {"pageToken": _enc(after)} if after else {}
    if level == "ad":
        params = {"q": "criteria", "pageSize": str(max(1, min(int(limit), 100))),
                  "intendedStatuses": f"List({','.join(words)})",
                  **({"campaigns": f"List({_vals('sponsoredCampaign', [parent])[0]})"} if parent else {}), **tok}
        page = await c.json("GET", _url(f"adAccounts/{aid}/creatives", **params), headers=_headers("FINDER"))
    else:
        crit = {"status": words, **({"campaignGroup": _vals("sponsoredCampaignGroup", [parent])} if parent else {})}
        path = "adCampaignGroups" if level == "campaign" else "adCampaigns"
        page = await c.json("GET", _url(f"adAccounts/{aid}/{path}", q="search", pageSize=str(max(1, min(int(limit), 1000))),
                                        search=_crit(**crit), **tok), headers=_headers())
    items = []
    for e in page.get("elements") or []:
        if not isinstance(e, dict):
            continue
        i = _tail(e.get("id"))
        par = _tail(e.get("campaign")) if level == "ad" else _tail(e.get("campaignGroup")) if level == "adset" else None
        items.append({"id": i, "name": e.get("name") or (f"Creative {i}" if level == "ad" else ""),
                      "status": e.get("intendedStatus") if level == "ad" else e.get("status"), "parent_id": par or None})
    return {"account_id": aid, "level": level, "items": items,
            "next_after": (page.get("metadata") or {}).get("nextPageToken") or None}


# What LinkedIn Ads is for venxr (kit/describe.py): its levels, money unit and how list_objects lists them.
D.register(c, D.describe_answer(
    label="LinkedIn Ads", color="#0a66c2", money="major",
    paging={"cursor_out": "next_after", "cursor_in": "after"},
    levels=[{"key": "campaign", "label": "Campaign group", "parent": None},
            {"key": "adset", "label": "Campaign", "parent": "campaign", "parent_field": "parent_id"},
            {"key": "ad", "label": "Ad", "parent": "adset", "parent_field": "parent_id"}],
    list_tool="list_objects",
    inputs={"account": "account_id", "level": "level", "parent": "parent_id", "statuses": "statuses", "cursor": "after"},
    items="items", status="status", active=["ACTIVE"]))


@c.tool(deadline_arg="deadline")
async def get_setup(ctx: Context, account_id: str, levels: list[str] | None = None,
                    campaign_ids: list[str] | None = None, adset_ids: list[str] | None = None,
                    ad_ids: list[str] | None = None, statuses: list[str] | None = None, max_ads: int = 5000,
                    deadline: float | None = None) -> dict[str, Any]:
    """Campaign groups (level campaign), campaigns (level adset) and creatives (level ad) as they are set up:
    status and serving holds, objective, bidding, budgets, run dates, targeting (locations, interface locales, age,
    gender, matched audiences), placements (LinkedIn Audience Network), each ad's landing page, headline, text,
    call to action, review status and the campaign's URL tracking parameters. The shared setup shape
    (kit/setup.py), for quality checks."""
    aid = c.allow(account_id)
    if not _ID.match(aid):
        raise ToolError(f"'{aid}' isn't a LinkedIn ad account id (digits).")
    lv, want = S.levels_arg(levels), S.statuses_arg(statuses)
    gids, cids, crids = (_ids_arg(campaign_ids, "campaign group"), _ids_arg(adset_ids, "campaign"),
                         _ids_arg(ad_ids, "creative"))

    def words(kind: str) -> list[str]:
        return [w for s in sorted(want) for w in LI_WANT[kind][s]]
    acct = await c.json("GET", _url(f"adAccounts/{aid}"), headers=_headers())
    # campaign groups are read for every level: campaigns and creatives are kept only under the groups kept
    raw_groups = await _finder(f"adAccounts/{aid}/adCampaignGroups", {"q": "search", "pageSize": "1000", "search": _crit(
        status=words("group"), id=_vals("sponsoredCampaignGroup", gids))})
    groups: dict[str, dict[str, Any]] = {}
    for g in raw_groups:
        rs, bo = g.get("runSchedule") or {}, g.get("budgetOptimization") or {}
        groups[str(g.get("id"))] = S.obj(
            "campaign", id=g.get("id"), name=g.get("name"), status=S.shared_status(g.get("status"), LI_STATUS),
            delivery=_serving(g.get("servingStatuses")), objective=g.get("objectiveType"),
            bid_strategy=bo.get("bidStrategy"), daily_budget=_money(g.get("dailyBudget")),
            lifetime_budget=_money(g.get("totalBudget")), start=_day_ms(rs.get("start")),
            end=_day_ms(rs.get("end"), exclusive=True),
            extra={"budget_optimization": bo.get("budgetOptimizationStrategy"),
                   "serving_statuses": list(g.get("servingStatuses") or []), "test": bool(g.get("test"))})
    camps: dict[str, dict[str, Any]] = {}
    if ("adset" in lv or "ad" in lv) and groups:
        crit = {"status": words("campaign"), "id": _vals("sponsoredCampaign", cids),
                "campaignGroup": _vals("sponsoredCampaignGroup", gids)}
        raw = await _finder(f"adAccounts/{aid}/adCampaigns", {"q": "search", "pageSize": "1000",
                                                              "search": _crit(**crit)},
                            keep=lambda x: _tail(x.get("campaignGroup")) in groups)
        facets = {str(x.get("id")): _facets(x.get("targetingCriteria")) for x in raw}
        geos = await _geo_names({u for inc, exc in facets.values() for f in ("locations", "profileLocations")
                                 for u in inc.get(f, []) + exc.get(f, [])})
        for cp in raw:
            i, gid = str(cp.get("id")), _tail(cp.get("campaignGroup"))
            inc, exc = facets[i]
            ages = [tuple(map(int, m.groups())) for v in inc.get("ageRanges", []) for m in [_AGE.search(v)] if m]
            sexes = {_tail(v).upper() for v in inc.get("genders", [])}
            loc = cp.get("locale") or {}
            otype, offsite = cp.get("optimizationTargetType"), bool(cp.get("offsiteDeliveryEnabled"))
            rs = cp.get("runSchedule") or {}
            camps[i] = S.obj(
                "adset", id=i, name=cp.get("name"), campaign_id=gid,
                status=S.shared_status(cp.get("status"), LI_STATUS), delivery=_serving(cp.get("servingStatuses")),
                objective=cp.get("objectiveType") or groups[gid].get("objective"), optimization_goal=otype,
                bid_strategy=_bid(otype), bid_amount=None if _bid(otype) == "MAXIMUM_DELIVERY" else _money(
                    cp.get("unitCost")),
                daily_budget=_money(cp.get("dailyBudget")), lifetime_budget=_money(cp.get("totalBudget")),
                start=_day_ms(rs.get("start")), end=_day_ms(rs.get("end"), exclusive=True),
                languages=[_tail(v) for v in inc.get("interfaceLocales", [])] or (
                    [f"{loc.get('language')}_{loc.get('country')}"] if loc.get("language") else []),
                age_min=min(a for a, _ in ages) if ages else None,
                age_max=(None if max(b for _, b in ages) > 200 else max(b for _, b in ages)) if ages else None,
                genders=("women" if sexes == {"FEMALE"} else "men" if sexes == {"MALE"} else "all"),
                placements=["linkedin"] + (["audience_network"] if offsite else []),
                audiences=[v.removeprefix("urn:li:") for f in ("audienceMatchingSegments", "dynamicSegments")
                           for v in inc.get(f, [])],
                excluded_audiences=[v.removeprefix("urn:li:") for f in ("audienceMatchingSegments", "dynamicSegments")
                                    for v in exc.get(f, [])],
                frequency_cap=bool((cp.get("optimizationPreference") or {}).get("frequencyOptimizationPreference")),
                extra={"campaign_type": cp.get("type"), "format": cp.get("format"), "cost_type": cp.get("costType"),
                       "locale": f"{loc.get('language')}_{loc.get('country')}" if loc else None,
                       "locations": [geos.get(u, u) for f in ("locations", "profileLocations") for u in inc.get(f, [])],
                       "excluded_locations": [geos.get(u, u) for f in ("locations", "profileLocations")
                                              for u in exc.get(f, [])],
                       "targeting_facets": sorted(inc), "audience_expansion": bool(cp.get("audienceExpansionEnabled")),
                       "audience_network": offsite, "pacing": cp.get("pacingStrategy"),
                       "serving_statuses": list(cp.get("servingStatuses") or [])})
    ads: list[dict[str, Any]] = []
    truncated = False
    if "ad" in lv and camps:
        cap = max(1, min(int(max_ads or 5000), 50000))
        base = {"q": "criteria", "pageSize": "100", "intendedStatuses": f"List({','.join(words('creative'))})"}
        if crids:
            base["creatives"] = f"List({','.join(_vals('sponsoredCreative', crids))})"
        # creatives are filtered by campaign only when ids were asked for (a long campaign list would not fit a URL)
        chunks = [sorted(camps)[k:k + 50] for k in range(0, len(camps), 50)] if (gids or cids) else [[]]
        raw: list[dict[str, Any]] = []
        for ch in chunks:
            params = {**base, **({"campaigns": f"List({','.join(_vals('sponsoredCampaign', ch))})"} if ch else {})}
            raw += await _finder(f"adAccounts/{aid}/creatives", params, "FINDER", cap - len(raw),
                                 lambda x: _tail(x.get("campaign")) in camps)
            if len(raw) > cap:
                break
        truncated = len(raw) > cap
        raw = raw[:cap]
        posts = await _posts([str((x.get("content") or {}).get("reference") or "") for x in raw])
        track, track_read = await _tracking(aid, sorted({_tail(x.get("campaign")) for x in raw}))
        for cr in raw:
            cid = _tail(cr.get("campaign"))
            rv, ct = cr.get("review") or {}, _content(cr, posts)
            holds = [str(x).upper() for x in cr.get("servingHoldReasons") or []]
            ads.append(S.obj(
                "ad", id=_tail(cr.get("id")), name=cr.get("name") or None, campaign_id=camps[cid]["campaign_id"],
                adset_id=cid, status=S.shared_status(cr.get("intendedStatus"), LI_STATUS),
                delivery="SERVING" if cr.get("isServing") else (holds or [None])[0],
                review_status=REVIEW.get(str(rv.get("status") or "").upper()), format=ct.get("format"),
                headline=ct.get("headline"), body=ct.get("body"), cta=ct.get("cta"), link_url=ct.get("link_url"),
                url_parameters=track.get(cid),
                extra={"content_reference": (cr.get("content") or {}).get("reference"), "serving_holds": holds,
                       "rejection_reasons": list(rv.get("rejectionReasons") or []), "landing_pages": ct["pages"],
                       "lead_gen_form": bool((cr.get("leadgenCallToAction") or {}).get("destination")),
                       **({} if cid in track_read else {"link_unread": "LinkedIn's URL tracking parameters for this campaign weren't read"})}))
    return S.setup_result("account_id", aid, currency=acct.get("currency"), labels=LABELS,
                          campaigns=list(groups.values()) if "campaign" in lv else [],
                          adsets=list(camps.values()) if "adset" in lv else [], ads=ads, truncated=truncated)


def main() -> None:
    c.run(8000)


if __name__ == "__main__":
    main()
