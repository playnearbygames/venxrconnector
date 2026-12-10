"""Flipkart Ads connector (MCP server). Flipkart Advertising APIs 1.0.0 (advertising.flipkart.com/swagger-docs).

The advertiser signs in through Flipkart's login window and grants a partner app access; the access token (one day,
renewed by the backend) arrives as X-Platform-Token. One login can read several ad accounts.

Tools:
- list_accounts: the ad accounts this login can use (seller or brand, with its business account)
- run_report: delivery and sales by account, campaign, ad group or product over a date range, in venxr's shared
  column names (PLA and PCA campaigns)
- run_insights: Flipkart's own insight tables: placement x product, keyword, search term
- retail_report: sales or traffic per listing (the retail APIs, not ads)
- get_setup: campaigns, ad groups and their products as they are set up, in the shared setup shape for QC
- writable_fields / get_objects / update_objects: approved changes (status, name, budget, end date; an ad group's
  bids per placement and keywords)
- live_creatable_fields / create_campaign / create_ad_groups: a new PLA campaign, made as a draft, and its products

Flipkart's hierarchy: business account > ad account > campaign > ad group > banner (a product, by its FSN, or a
creative). venxr's levels: adset = ad group, ad = banner. Money is rupees. Dates are days in India time (IST); the
API takes them as epoch milliseconds. Limit: 20 requests a second for ads, 12 for retail.
"""
from __future__ import annotations

import asyncio
import os
import re
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from kit import ApiError, Connector, Context, ToolError, current, short
from kit import describe as D
from kit import setup as S

API = os.getenv("FLIPKART_ADS_API_URL", "https://ads.api.flipkart.net").rstrip("/")
IST = ZoneInfo("Asia/Kolkata")
CAMPAIGN_PAGE, INSIGHT_PAGE, MAX_PAGES = 400, 500, 200
MAX_DAYS = 93                     # by_day asks one day at a time: keep a daily report to a quarter
DAYS_AT_ONCE = 5                  # ...a few days in flight, well under Flipkart's 20 requests a second
_ID = re.compile(r"^[A-Za-z0-9_\-]{1,80}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SNAKE = re.compile(r"(?<=[a-z0-9])([A-Z])")
PRODUCTS = ("PLA", "PCA")
KINDS = {"placement": "PLACEMENT", "keyword": "KEYWORD", "search_term": "SEARCHTERM"}
STATUS = {"ACTIVE": "ACTIVE", "LIVE": "ACTIVE", "PAUSED": "PAUSED", "ABORTED": "REMOVED", "DRAFT": "DRAFT"}
LIVE = {"LIVE": "ACTIVE"}        # an object as it is now, in the words a change is asked in
LABELS = {"campaign": "Campaign", "adset": "Ad group", "ad": "Product"}
PLACEMENTS = ("HOME_PAGE", "SEARCH_PAGE", "SEARCH_PAGE_TOP_SLOT", "BROWSE_PAGE", "BROWSE_PAGE_TOP_SLOT", "PRODUCT_PAGE")
BID = {p: "bid_" + p.lower() for p in PLACEMENTS}       # the bid per click on one placement, as a field
# what an approved change may touch, by kind (modules/ads/live.py); money in paise (hundredths of a rupee).
# ABORTED ends a campaign for good.
WRITABLE = {
    "campaign": {"status": {"choice": ["ACTIVE", "PAUSED", "ABORTED"]}, "name": "text", "budget": "money",
                 "end_time": "time"},
    "adset": {"status": {"choice": ["ACTIVE", "PAUSED"]}, "budget": "money", **{f: "money" for f in BID.values()},
              "keywords_phrase": "set", "keywords_exact": "set", "keywords_excluded": "set"},
}

c = Connector("flipkart_ads", "Flipkart Ads", account_key="account_id",
              instructions="Flipkart Ads: ad accounts, campaign and product performance, keyword and search-term "
                           "insights, retail sales and traffic, campaign setup, and approved changes and new "
                           "campaigns.")


def _auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {current().token}", "accept": "application/json"}


def _ms(d: date, end: bool = False) -> int:
    t = datetime.combine(d, datetime.max.time().replace(microsecond=0) if end else datetime.min.time(), IST)
    return int(t.timestamp()) * 1000


def _day(stamp: Any) -> str | None:
    """A Flipkart timestamp (milliseconds, or seconds in some answers) as an India-time day."""
    try:
        n = float(stamp)
    except (TypeError, ValueError):
        return None
    return datetime.fromtimestamp(n / 1000 if n > 1e11 else n, IST).date().isoformat() if n > 0 else None


def _dates(start_date: str, end_date: str) -> tuple[date, date]:
    if not (_DATE.match(str(start_date)) and _DATE.match(str(end_date))):
        raise ToolError("start_date and end_date are YYYY-MM-DD.")
    s, u = date.fromisoformat(start_date), date.fromisoformat(end_date)
    if u < s:
        raise ToolError("end_date is before start_date.")
    return s, u


def _base(account_id: Any, business_account_id: Any) -> tuple[str, str]:
    aid = c.allow(account_id)
    ba = str(business_account_id or aid).strip()         # a seller's business account is the seller itself
    if not (_ID.match(aid) and _ID.match(ba)):
        raise ToolError("account_id and business_account_id come from list_accounts.")
    return aid, f"{API}/flipkart-ads/ba/{ba}/aa/{aid}"


# ----------------------------------------------------------------------------- accounts
@c.tool()
async def list_accounts(ctx: Context) -> dict[str, Any]:
    """Every Flipkart ad account this login can use: id, name, type (seller or brand), its business account and
    the access level. Money is always rupees and days are India time."""
    out: list[dict[str, Any]] = []
    cursor = None
    for _ in range(50):
        page = await c.json("GET", f"{API}/ads/v3/users/authorised_accounts", headers=_auth(),
                            params={"cursor": cursor} if cursor else None)
        data = page.get("data") or {}
        for key, a in (data.items() if isinstance(data, dict) else []):
            if not isinstance(a, dict) or (a.get("account_type") or "ad_account") != "ad_account":
                continue
            aid = str(a.get("id") or key)
            out.append({"id": aid, "name": a.get("name") or aid, "business_account_id": str(a.get("parent_id") or aid),
                        "type": a.get("type"), "status": str(a.get("status") or "").upper() or None,
                        "access": a.get("access_level"), "currency": "INR", "timezone": "Asia/Kolkata"})
        cursor = page.get("next_cursor")
        if not cursor:
            break
    out = c.only_allowed(sorted(out, key=lambda a: (str(a["name"]).lower(), a["id"])))
    return {"accounts": out, "count": len(out)}


# ----------------------------------------------------------------------------- reads
def _metrics(x: dict[str, Any]) -> dict[str, Any]:
    m = x.get("metricsInfo") or x.get("metrics") or {}
    du, iu = int(m.get("directUnits") or 0), int(m.get("indirectUnits") or 0)
    dr, ir = float(m.get("directRevenue") or 0), float(m.get("indirectRevenue") or 0)
    units = du + iu if (du or iu) else int(m.get("totalConvertedUnits") or 0)
    revenue = dr + ir if (dr or ir) else float(m.get("totalConvertedRevenue") or 0)
    return {"spend": round(float(m.get("cost") or 0), 2), "impressions": int(m.get("views", m.get("view")) or 0),
            "clicks": int(m.get("clicks") or 0), "conversions": units, "conversion_value": round(revenue, 2),
            "direct_units": du, "indirect_units": iu, "direct_revenue": round(dr, 2), "indirect_revenue": round(ir, 2)}


SUM = ("spend", "impressions", "clicks", "conversions", "conversion_value", "direct_units", "indirect_units",
       "direct_revenue", "indirect_revenue")


def _add(into: dict[str, Any], m: dict[str, Any]) -> None:
    for k in SUM:
        into[k] = round(into.get(k, 0) + m[k], 2) if isinstance(m[k], float) else into.get(k, 0) + m[k]


async def _campaigns(base: str, s: date, u: date, products: tuple[str, ...] = PRODUCTS) -> list[dict[str, Any]]:
    """Every campaign of the ad account with its metrics over [s, u]."""
    out: list[dict[str, Any]] = []
    for n in range(1, MAX_PAGES + 1):
        q: list[tuple[str, Any]] = [("pageSize", CAMPAIGN_PAGE), ("pageNumber", n), ("startDate", _ms(s)),
                                    ("endDate", _ms(u, True))] + [("adProduct[]", p) for p in products]
        page = await c.json("GET", f"{base}/campaigns", headers=_auth(), params=q)
        got = [x for x in page.get("data") or [] if isinstance(x, dict)]
        out += got
        if len(got) < CAMPAIGN_PAGE:
            return out
    S.cut("campaigns", len(out))
    return out


async def _insights(base: str, s: date, u: date, kind: str, product: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for n in range(1, MAX_PAGES + 1):
        page = await c.json("GET", f"{base}/insights", headers=_auth(),
                            params={"pageSize": INSIGHT_PAGE, "pageNumber": n, "startDate": _ms(s),
                                    "endDate": _ms(u, True), "type": kind, "adProduct": product})
        got = page.get("insights") or []
        out += [x for x in got if isinstance(x, dict)]
        if not page.get("hasNextPage") or not got or len(out) > c.max_rows:
            return out
    return out


def _head(acct: dict[str, Any], day: str | None) -> dict[str, Any]:
    return {"account_id": acct["id"], "account_name": acct.get("name"), "currency": "INR", **({"date": day} if day else {})}


async def _period(base: str, acct: dict[str, Any], level: str, s: date, u: date, day: str | None) -> list[dict[str, Any]]:
    """One period's rows at a level. Account and campaign come from the campaign list; ad group and product from
    the placement insights (PLA and PCA), added up over placements."""
    camps = await _campaigns(base, s, u)
    names = {str(x.get("id")): x for x in camps}
    if level in ("account", "campaign"):
        rows: dict[str, dict[str, Any]] = {}
        for x in camps:
            key = "" if level == "account" else str(x.get("id"))
            row = rows.setdefault(key, {**_head(acct, day), **({} if level == "account" else {
                "campaign_id": key, "campaign_name": x.get("name"), "campaign_type": x.get("type")})})
            _add(row, _metrics(x))
        return list(rows.values()) or ([{**_head(acct, day), **{k: 0 for k in SUM}}] if level == "account" else [])
    rows = {}
    for product in PRODUCTS:
        for x in await _insights(base, s, u, "PLACEMENT", product):
            cid, gid, pid = str(x.get("id") or ""), str(x.get("adGroupId") or ""), str(x.get("productId") or "")
            key = f"{cid}|{gid}" + (f"|{pid}" if level == "ad" else "")
            row = rows.setdefault(key, {**_head(acct, day), "campaign_id": cid,
                                        "campaign_name": (names.get(cid) or {}).get("name"), "adset_id": gid,
                                        **({"ad_id": pid, "ad_name": x.get("productName")} if level == "ad" else {})})
            _add(row, _metrics(x))
    return list(rows.values())


async def _name_groups(rows: list[dict[str, Any]], bases: dict[str, str]) -> None:
    """Insight rows carry an ad group's id only: add its name, read once per campaign (the first 100 campaigns)."""
    wanted = list(dict.fromkeys((r["account_id"], r["campaign_id"]) for r in rows if r.get("campaign_id")))[:100]
    gate = asyncio.Semaphore(DAYS_AT_ONCE)
    names: dict[tuple[str, str], str] = {}

    async def one(aid: str, cid: str) -> None:
        async with gate:
            try:
                for g in await _groups(bases[aid], cid):
                    names[(cid, str(g.get("id")))] = str(g.get("name") or "")
            except ApiError:                              # a name is a nicety: the numbers stand without it
                pass
    await asyncio.gather(*(one(a, cid) for a, cid in wanted))
    for r in rows:
        name = names.get((r.get("campaign_id"), r.get("adset_id")))
        if name:
            r["adset_name"] = name


@c.tool(deadline_arg="deadline")
async def run_report(ctx: Context, accounts: list[dict], start_date: str, end_date: str, level: str = "campaign",
                     by_day: bool = False, wait_s: float = 40, deadline: float | None = None) -> dict[str, Any]:
    """Performance of up to 20 ad accounts (as list_accounts returned them) over a date range (India time),
    optionally per day. level: account, campaign, adset (ad group) or ad (a product, by its FSN). Columns use
    venxr's shared names: spend (rupees), impressions (ad views), clicks, conversions (units sold, direct plus
    indirect) and conversion_value (revenue, direct plus indirect); direct and indirect come as their own columns
    too. Per day is read one day at a time, so keep it to 93 days."""
    if level not in ("account", "campaign", "adset", "ad"):
        raise ToolError("level must be account, campaign, adset (ad group) or ad (product).")
    accs = [a for a in accounts or [] if isinstance(a, dict) and a.get("id")]
    if not accs or len(accs) > 20:
        raise ToolError("Pass 1 to 20 accounts from list_accounts.")
    s, u = _dates(start_date, end_date)
    days = (u - s).days + 1
    if by_day and days > MAX_DAYS:
        raise ToolError(f"A per-day report covers at most {MAX_DAYS} days; ask for a shorter range or totals.")
    rows: list[dict[str, Any]] = []
    for a in accs:
        aid, base = _base(a["id"], a.get("business_account_id"))
        acct = {**a, "id": aid}
        if not by_day:
            rows += await _period(base, acct, level, s, u, None)
            continue
        gate = asyncio.Semaphore(DAYS_AT_ONCE)

        async def one_day(d: date) -> list[dict[str, Any]]:
            async with gate:
                return await _period(base, acct, level, d, d, d.isoformat())
        for part in await asyncio.gather(*(one_day(s + timedelta(days=k)) for k in range(days))):
            rows += part
    if level in ("adset", "ad"):
        await _name_groups(rows, {a["id"]: _base(a["id"], a.get("business_account_id"))[1] for a in accs})
    return c.rows_out(rows, status="done")


@c.tool(deadline_arg="deadline")
async def run_insights(ctx: Context, account_id: str, start_date: str, end_date: str, kind: str = "placement",
                       ad_product: str = "PLA", business_account_id: str | None = None,
                       deadline: float | None = None) -> dict[str, Any]:
    """Flipkart's insight tables for one ad account over a date range. kind: placement (each ad group's products
    by where the ad showed), keyword (the keyword a click was attributed to, with its match type) or search_term
    (what shoppers typed). ad_product: PLA or PCA. Keyword and search-term tables are heavy: ask once a day."""
    if kind not in KINDS or ad_product not in PRODUCTS:
        raise ToolError("kind: placement, keyword or search_term; ad_product: PLA or PCA.")
    aid, base = _base(account_id, business_account_id)
    s, u = _dates(start_date, end_date)
    rows = []
    for x in await _insights(base, s, u, KINDS[kind], ad_product):
        row = {"account_id": aid, "campaign_id": x.get("id"), "adset_id": x.get("adGroupId"), "ad_product": ad_product}
        if kind == "placement":
            row.update(product_id=x.get("productId"), product_name=x.get("productName"), placement=x.get("placementType"),
                       converted_product_id=None if x.get("convertedFsn") in (None, "", "null") else x.get("convertedFsn"))
        elif kind == "keyword":
            row.update(keyword=x.get("attributedKeyword"), match_type=x.get("keywordMatchType"))
        else:
            row["search_term"] = x.get("augmentedQuery")
        rows.append({**row, **_metrics(x)})
    return c.rows_out(rows, kind=kind)


RETAIL = {
    "sales": ("salesMetrics", "salesMetricsByDate", "salesMetrics",
              "grossUnits grossAmount fAssuredUnits fbfUnits returnedUnits returnedAmount cancelledUnits cancelledAmount"),
    "traffic": ("trafficMetrics", "trafficMetricsByDate", "trafficMetrics", "impression buyNowClicks addToCartClicks ppv"),
}


@c.tool(deadline_arg="deadline")
async def retail_report(ctx: Context, account_id: str, start_date: str, end_date: str, kind: str = "sales",
                        interval: str = "day", max_pages: int = 20, deadline: float | None = None) -> dict[str, Any]:
    """Retail numbers per listing for a seller (not ads). kind: sales (gross, cancelled and returned units and
    rupees; day for the last 30 days, week for the last 52 weeks; complete up to two days ago) or traffic (product
    views, add-to-cart and buy-now clicks; one day per request by day, or weeks). interval: day or week (a week's
    row carries its Monday)."""
    if kind not in RETAIL or interval not in ("day", "week"):
        raise ToolError("kind: sales or traffic; interval: day or week.")
    aid = c.allow(account_id)
    s, u = _dates(start_date, end_date)
    if interval == "day" and (u - s).days + 1 > (30 if kind == "sales" else 1):
        raise ToolError("By day, sales covers at most 30 days per request and traffic one day. Use interval week "
                        "for longer.")
    top, by_date, inner, fields = RETAIL[kind]
    query = ("query listingMetrics($input: ListingMetricsInput) { listingMetrics(input: $input) { %s { metrics { "
             "listingId %s { date %s { %s } } } pageSize totalPages } } }" % (top, by_date, inner, fields))
    rows: list[dict[str, Any]] = []
    pages = 1
    n = 1
    while n <= min(pages, max(1, min(int(max_pages), 1000))):
        body = {"query": query, "variables": {"input": {"marketPlace": "FLIPKART", "page": n, "interval": interval,
                                                        "date": {"from": s.isoformat(), "to": u.isoformat()}}}}
        r = await c.json("POST", f"{API}/flipkart-retail-data/ba/{aid}/aa/{aid}", json=body,
                         headers={**_auth(), "Content-Type": "application/json", "x-marketplace-domain": "FLIPKART",
                                  "x-marketplace-context": "FLIPKART"})
        if r.get("graphErrors"):
            raise ApiError(str(r["graphErrors"][0])[:200])
        part = (((r.get("data") or {}).get("listingMetrics") or {}).get(top)) or {}
        pages = int(part.get("totalPages") or 1)
        for m in part.get("metrics") or []:
            for d in m.get(by_date) or []:
                rows.append({"account_id": aid, "listing_id": m.get("listingId"), "date": d.get("date"),
                             **{_SNAKE.sub(r"_\1", k).lower(): v for k, v in (d.get(inner) or {}).items()}})
        n += 1
        if len(rows) > c.max_rows:
            break
    return c.rows_out(rows, kind=kind, interval=interval, pages_read=n - 1, total_pages=pages)


# ----------------------------------------------------------------------------- setup (QC)
def _budget(o: dict[str, Any], daily: bool) -> float | None:
    """The budget when it is of the kind asked (a day's, or the whole run's)."""
    b = o.get("budget")
    return float(b) if b not in (None, "") and (o.get("budgetType") == "DAILY_BUDGET") == daily else None


def _campaign(o: dict[str, Any]) -> dict[str, Any]:
    st = S.shared_status(o.get("status"), STATUS)
    return S.obj("campaign", id=o.get("id"), name=o.get("name"), status=st, delivery=str(o.get("status") or "").upper(),
                 objective=o.get("type"), bid_strategy=o.get("costModel"), start=_day(o.get("startDate")),
                 end=_day(o.get("endDate")), daily_budget=_budget(o, True), lifetime_budget=_budget(o, False),
                 extra={"budget_period": o.get("budgetType"), "pacing": o.get("pacing"), "marketplace": o.get("marketplace")})


def _words(v: Any) -> list[str]:
    """A keyword list as plain words, A to Z (Flipkart sends words or {keyword: …} objects)."""
    out = [str(x.get("keyword") or x.get("name") or "") if isinstance(x, dict) else str(x)
           for x in (v if isinstance(v, (list, tuple, set)) else []) if x]
    return sorted({w.strip() for w in out if w.strip()})


def _keywords(g: dict[str, Any]) -> tuple[list[str], list[str]]:
    kw = ((g.get("targeting") or {}).get("keywords")) or {}
    inc = kw.get("included") or {}
    return sorted(set(_words(inc.get("phrase")) + _words(inc.get("exact")))), _words(kw.get("excluded"))


def _adset(g: dict[str, Any], campaign_id: str) -> dict[str, Any]:
    st = S.shared_status(g.get("status"), STATUS)
    bids = {str(p.get("type")): p.get("absoluteCost") for p in ((g.get("costVariation") or {}).get("placements")) or []
            if isinstance(p, dict) and p.get("type")}
    if isinstance(g.get("placements"), dict):             # the shape a bid update is sent in
        bids.update({str(k): v for k, v in g["placements"].items()})
    inc, exc = _keywords(g)
    top = max((float(v) for v in bids.values() if v not in (None, "")), default=None)
    return S.obj("adset", id=g.get("id"), name=g.get("name"), status=st, delivery=str(g.get("uiStatus") or "").upper() or st,
                 campaign_id=campaign_id, bid_strategy=g.get("costModel"), bid_amount=top,
                 placements=[k for k, v in bids.items() if v], daily_budget=_budget(g, True),
                 lifetime_budget=_budget(g, False),
                 extra={"keywords": inc, "excluded_keywords": exc, "product_count": g.get("productCount"),
                        "budget_period": g.get("budgetType")})


def _ads(g: dict[str, Any], campaign_id: str, group_status: str | None) -> list[dict[str, Any]]:
    products = {str(p.get("id")): p for p in g.get("products") or [] if isinstance(p, dict)}
    out = []
    for b in g.get("banners") or []:
        if not isinstance(b, dict) or not b.get("id"):
            continue
        p = products.get(str(b.get("productId"))) or {}
        st = S.shared_status(b.get("status"), STATUS) or group_status
        out.append(S.obj("ad", id=b.get("id"), name=p.get("title") or b.get("productId") or b.get("id"), status=st,
                         delivery=st, campaign_id=campaign_id, adset_id=g.get("id"), format="PRODUCT",
                         headline=p.get("title"),
                         extra={"product_id": b.get("productId"), "brand": p.get("brand"), "min_price": p.get("minPrice"),
                                "max_price": p.get("maxPrice")}))
    return out


async def _groups(base: str, campaign_id: str) -> list[dict[str, Any]]:
    r = await c.json("GET", f"{base}/campaigns/{campaign_id}/adgroups", headers=_auth())
    got = r.get("data") if isinstance(r, dict) else r
    return [g for g in (got or []) if isinstance(g, dict)]


@c.tool()
async def list_objects(ctx: Context, account_id: str, level: str, business_account_id: str | None = None,
                       parent_id: str | None = None, statuses: list[str] | None = None, after: str | None = None,
                       limit: int = 100) -> dict[str, Any]:
    """One level of an ad account, one page at a time: campaigns, or ad groups (level adset; parent_id: a campaign,
    which ad groups need). Each item: id, name, status (Flipkart's word: LIVE, ACTIVE, PAUSED, ABORTED, DRAFT) and
    parent_id. statuses keeps only those. Pass next_after back as after."""
    _aid, base = _base(account_id, business_account_id)
    if level not in ("campaign", "adset"):
        raise ToolError("level must be campaign or adset (ad group).")
    want = {str(v).upper() for v in statuses or []}
    if level == "adset":
        if not parent_id or not _ID.match(str(parent_id)):
            raise ToolError("Ad groups are listed per campaign: give parent_id (a campaign id).")
        rows, nxt = await _groups(base, str(parent_id)), None
    else:
        if parent_id is not None:
            raise ToolError("Campaigns have no parent_id.")
        n = int(after) if str(after or "").isdigit() else 1
        size = max(1, min(int(limit), CAMPAIGN_PAGE))
        today = datetime.now(IST).date()
        q: list[tuple[str, Any]] = [("pageSize", size), ("pageNumber", n), ("startDate", _ms(today)),
                                    ("endDate", _ms(today, True))] + [("adProduct[]", x) for x in PRODUCTS]
        page = await c.json("GET", f"{base}/campaigns", headers=_auth(), params=q)
        rows = [x for x in page.get("data") or [] if isinstance(x, dict)]
        nxt = str(n + 1) if len(rows) == size else None
    items = [{"id": str(o.get("id")), "name": o.get("name") or "", "status": str(o.get("status") or "").upper(),
              "parent_id": str(parent_id) if level == "adset" else None}
             for o in rows if o.get("id") and (not want or str(o.get("status") or "").upper() in want)]
    return {"account_id": _aid, "level": level, "items": items, "next_after": nxt}


# What Flipkart Ads is for venxr (kit/describe.py): its levels, money unit and how list_objects lists them. Products
# sit inside an ad group's answer (no list of their own), so the listed levels stop at ad groups.
D.register(c, D.describe_answer(
    label="Flipkart Ads", color="#2874f0", money="major",
    paging={"cursor_out": "next_after", "cursor_in": "after"},
    levels=[{"key": "campaign", "label": "Campaign", "parent": None},
            {"key": "adset", "label": "Ad group", "parent": "campaign", "parent_field": "parent_id"}],
    list_tool="list_objects",
    inputs={"account": "account_id", "level": "level", "parent": "parent_id", "statuses": "statuses", "cursor": "after"},
    items="items", status="status", active=["LIVE", "ACTIVE"]))


@c.tool(deadline_arg="deadline")
async def get_setup(ctx: Context, account_id: str, business_account_id: str | None = None,
                    levels: list[str] | None = None, campaign_ids: list[str] | None = None,
                    adset_ids: list[str] | None = None, ad_ids: list[str] | None = None,
                    statuses: list[str] | None = None, max_ads: int = 5000,
                    deadline: float | None = None) -> dict[str, Any]:
    """Campaigns, ad groups (level adset) and their products (level ad: one per product in an ad group) as they
    are set up: status, type (PLA, PCA, display), budget and its type, dates, bids by placement, keywords and the
    product behind each ad. Money is rupees."""
    aid, base = _base(account_id, business_account_id)
    want, keep = S.levels_arg(levels), S.statuses_arg(statuses)
    cset, gset, aset = (set(map(str, x or [])) for x in (campaign_ids, adset_ids, ad_ids))
    today = datetime.now(IST).date()
    camps = [o for o in await _campaigns(base, today, today) if not cset or str(o.get("id")) in cset]
    camps = [o for o in camps if S.keep(S.shared_status(o.get("status"), STATUS), keep)]
    out_g: list[dict[str, Any]] = []
    out_a: list[dict[str, Any]] = []
    truncated = False
    if "adset" in want or "ad" in want:
        group_reads = await S.bounded(camps, lambda co: _groups(base, str(co.get("id"))), 5)
        for co, groups in zip(camps, group_reads):
            cid = str(co.get("id"))
            for g in groups:
                st = S.shared_status(g.get("status"), STATUS)
                if (gset and str(g.get("id")) not in gset) or not S.keep(st, keep):
                    continue
                out_g.append(_adset(g, cid))
                if "ad" in want and len(out_a) <= max_ads:
                    out_a += [a for a in _ads(g, cid, st) if not aset or a["id"] in aset]
        if len(out_a) > max_ads:
            out_a, truncated = out_a[:max_ads], True
    return S.setup_result("account_id", aid, currency="INR", labels=LABELS,
                          campaigns=[_campaign(o) for o in camps] if "campaign" in want else [],
                          adsets=out_g if "adset" in want else [], ads=out_a if "ad" in want else [],
                          truncated=truncated)


# ----------------------------------------------------------------------------- changes (approved on a card)
def _paise(v: Any) -> int | None:
    return None if v in (None, "") else int(round(float(v) * 100))


def _rupees(v: Any) -> float:
    return round(int(v) / 100, 2)


def _check_ids(ids: list[Any]) -> list[str]:
    out = list(dict.fromkeys(str(i).strip() for i in ids or []))
    if not out or len(out) > 100 or any(not _ID.match(i) for i in out):
        raise ToolError("Pass 1 to 100 ids.")
    return out


@c.tool()
async def writable_fields(ctx: Context) -> dict[str, Any]:
    """What venxr may change per level (adset = ad group). Money is in paise (hundredths of a rupee). An ad group
    is named by "<campaign id>/<ad group id>". bid_<placement>: the bid per click where the ad shows.
    keywords_*: the whole list each time."""
    return {"levels": WRITABLE, "money_unit": 100}


def _group_now(aid: str, cid: str, g: dict[str, Any]) -> dict[str, Any]:
    bids = {str(p.get("type")): p.get("absoluteCost") for p in ((g.get("costVariation") or {}).get("placements")) or []
            if isinstance(p, dict) and p.get("type")}
    if isinstance(g.get("placements"), dict):
        bids.update({str(k): v for k, v in g["placements"].items()})
    kw = ((g.get("targeting") or {}).get("keywords")) or {}
    inc = kw.get("included") or {}
    return {"id": f"{cid}/{g.get('id')}", "account_id": aid, "name": g.get("name") or "", "campaign_id": cid,
            "status": S.shared_status(g.get("status"), LIVE), "budget": _paise(g.get("budget")),
            **{BID[k]: _paise(bids.get(k)) for k in PLACEMENTS},
            "keywords_phrase": _words(inc.get("phrase")), "keywords_exact": _words(inc.get("exact")),
            "keywords_excluded": _words(kw.get("excluded"))}


@c.tool()
async def get_objects(ctx: Context, account_id: str, level: str, ids: list[str],
                      business_account_id: str | None = None) -> dict[str, Any]:
    """Campaigns (level campaign) or ad groups (level adset, each id "<campaign id>/<ad group id>") as they are
    now."""
    aid, base = _base(account_id, business_account_id)
    if level not in WRITABLE:
        raise ToolError("level must be campaign or adset (ad group).")
    want = list(dict.fromkeys(str(i).strip() for i in ids or []))[:100]
    objects, errors = [], {}
    if level == "campaign":
        for i in _check_ids(want):
            try:
                o = await c.json("GET", f"{base}/campaigns/{i}", headers=_auth(), retries=1)
            except ApiError as e:
                errors[i] = {"message": "not found in this ad account" if e.status == 404 else short(e)}
                continue
            o = o.get("data") if isinstance(o.get("data"), dict) else o
            objects.append({"id": i, "account_id": aid, "name": o.get("name") or "",
                            "status": S.shared_status(o.get("status"), LIVE), "budget": _paise(o.get("budget")),
                            "end_time": _day(o.get("endDate"))})
        return {"objects": objects, "errors": errors}
    by_campaign: dict[str, list[str]] = {}
    for i in want:
        cid, _, gid = i.partition("/")
        if not (_ID.match(cid) and _ID.match(gid)):
            errors[i] = {"message": 'an ad group id is "<campaign id>/<ad group id>"'}
            continue
        by_campaign.setdefault(cid, []).append(gid)
    for cid, gids in by_campaign.items():
        why = "not found in this campaign"
        try:
            groups = {str(g.get("id")): g for g in await _groups(base, cid)}
        except ApiError as e:
            groups, why = {}, short(e)
        for gid in gids:
            if gid in groups:
                objects.append(_group_now(aid, cid, groups[gid]))
            else:
                errors[f"{cid}/{gid}"] = {"message": why}
    return {"objects": objects, "errors": errors}


async def _change_campaign(base: str, cid: str, params: dict[str, Any]) -> None:
    body: dict[str, Any] = {}
    if params.get("name") is not None:
        body["name"] = str(params["name"])
    if params.get("budget") not in (None, ""):
        body["budget"] = _rupees(params["budget"])
    if params.get("end_time"):
        body["endDate"] = _ms(date.fromisoformat(str(params["end_time"])[:10]), True)
    if body:
        await c.json("PATCH", f"{base}/campaigns/{cid}", headers=_auth(), json=body, retries=1)
    status = str(params.get("status") or "").upper()
    if status:                                            # last, so a new budget is in before it goes live
        verb = {"ACTIVE": "LIVE", "PAUSED": "PAUSED", "ABORTED": "ABORTED"}.get(status)
        if not verb:
            raise ValueError("status must be ACTIVE, PAUSED or ABORTED")
        await c.json("PATCH", f"{base}/campaigns/{cid}/actions", headers=_auth(), json={"status": verb}, retries=1)


async def _change_group(base: str, aid: str, cid: str, gid: str, params: dict[str, Any]) -> None:
    item: dict[str, Any] = {"id": gid}
    if params.get("budget") not in (None, ""):
        item["budget"] = _rupees(params["budget"])
    bids = {k: _rupees(params[BID[k]]) for k in PLACEMENTS if params.get(BID[k]) not in (None, "")}
    if bids:
        item["placements"] = bids
    lists = [k for k in ("keywords_phrase", "keywords_exact", "keywords_excluded") if k in params]
    if lists:              # Flipkart takes the three lists together: the ones not being changed are sent as they are
        g = next((x for x in await _groups(base, cid) if str(x.get("id")) == gid), None)
        if g is None:
            raise ValueError("not found in this campaign")
        now = _group_now(aid, cid, g)
        got = {k: _words(params[k]) if k in params else now[k] for k in ("keywords_phrase", "keywords_exact",
                                                                         "keywords_excluded")}
        item["targeting"] = {"keywords": {"excluded": got["keywords_excluded"],
                                          "included": {"phrase": got["keywords_phrase"], "exact": got["keywords_exact"]}}}
    if len(item) > 1:
        await c.json("PATCH", f"{base}/campaigns/{cid}/adgroups", headers=_auth(), json=[item], retries=1)
    status = str(params.get("status") or "").upper()
    if status:
        verb = {"ACTIVE": "LIVE", "PAUSED": "PAUSED"}.get(status)
        if not verb:
            raise ValueError("an ad group's status must be ACTIVE or PAUSED")
        await c.json("PATCH", f"{base}/campaigns/{cid}/adgroups/{gid}/actions", headers=_auth(), json={"status": verb},
                     retries=1)


@c.write_tool()
async def update_objects(ctx: Context, account_id: str, level: str, items: list[dict[str, Any]],
                         business_account_id: str | None = None) -> dict[str, Any]:
    """Change campaigns or ad groups: items = [{id, params: {field: value}}] with fields from writable_fields
    (money in paise; an ad group id is "<campaign id>/<ad group id>"). Each item succeeds or fails on its own."""
    aid, base = _base(account_id, business_account_id)
    if level not in WRITABLE:
        raise ToolError("level must be campaign or adset (ad group).")
    results = []
    for it in list(items or [])[:50]:
        oid, params = str(it.get("id") or ""), dict(it.get("params") or {})
        bad = sorted(set(params) - set(WRITABLE[level]))
        cid, _, gid = oid.partition("/")
        if bad or not _ID.match(cid) or (level == "adset" and not _ID.match(gid)):
            results.append({"id": oid, "ok": False, "error": f"can't change {', '.join(bad)}" if bad else "not a valid id"})
            continue
        try:
            if level == "campaign":
                await _change_campaign(base, cid, params)
            else:
                await _change_group(base, aid, cid, gid, params)
            results.append({"id": oid, "ok": True})
        except (ApiError, TypeError, ValueError) as e:
            results.append({"id": oid, "ok": False, "error": short(e)})
    return {"account_id": aid, "results": results}


# ----------------------------------------------------------------------------- new campaigns (approved on a card)
# What venxr may create, by level and field kind (the same kinds as writable_fields). Each is one write tool.
CREATABLE = {
    "campaign": {"tool": "create_campaign", "required": ["name", "budget", "start_time"],
                 "about": "A new product (PLA) campaign, made as a draft. It runs after its products are added "
                          "(create an adset) and its status is changed to ACTIVE.",
                 "fields": {"name": "text", "budget": "money", "budget_type": {"choice": ["TOTAL_BUDGET", "DAILY_BUDGET"]},
                            "start_time": "time", "end_time": "time"},
                 "notes": "budget: at least 1,000 rupees. No end_time: it runs until the budget is used up."},
    "adset": {"tool": "create_ad_groups", "required": ["campaign_id", "product_ids"],
              "about": "Add products to a campaign. Flipkart makes the ad groups itself, one per product category.",
              "fields": {"campaign_id": "text", "product_ids": "set"},
              "notes": "product_ids: Flipkart product ids (FSN). For a draft campaign send every product; for a "
                       "live one only the new ones. Bids and keywords are then set with a change to the ad group."},
}


@c.tool()
async def live_creatable_fields(ctx: Context) -> dict[str, Any]:
    """What venxr may create per level (adset = ad groups, made from products), and each field's kind. Money is
    in paise."""
    return {"levels": CREATABLE, "money_unit": 100}


@c.write_tool()
async def create_campaign(ctx: Context, account_id: str, name: str, budget: int, start_time: str,
                          end_time: str | None = None, budget_type: str = "TOTAL_BUDGET",
                          business_account_id: str | None = None) -> dict[str, Any]:
    """A new PLA campaign, made as a draft: it runs only after its ad groups exist and its status is set to
    ACTIVE with update_objects. budget: paise (at least 1,000 rupees). budget_type: TOTAL_BUDGET or DAILY_BUDGET.
    start_time / end_time: a day (YYYY-MM-DD) in India time; no end: until the budget is used up."""
    aid, base = _base(account_id, business_account_id)
    budget_type = str(budget_type or "").upper()
    if not str(name or "").strip() or budget_type not in ("TOTAL_BUDGET", "DAILY_BUDGET"):
        raise ToolError("A campaign needs a name and a budget_type of TOTAL_BUDGET or DAILY_BUDGET.")
    if _rupees(budget) < 1000:
        raise ToolError("Flipkart's smallest campaign budget is 1,000 rupees.")
    try:
        body = {"name": name.strip(), "budget": _rupees(budget), "budgetType": budget_type,
                "startDate": _ms(date.fromisoformat(str(start_time)[:10])),
                **({"endDate": _ms(date.fromisoformat(str(end_time)[:10]), True)} if end_time else {})}
    except ValueError:
        raise ToolError("start_time and end_time are days, YYYY-MM-DD.") from None
    o = await c.json("POST", f"{base}/campaigns", headers=_auth(), json=body, retries=0)
    made = {"level": "campaign", "id": str(o.get("id")), "name": o.get("name"), "status": o.get("status")}
    return {"account_id": aid, "created": [made], "campaign": {**made, "type": o.get("type"), "budget": o.get("budget")}}


@c.write_tool()
async def create_ad_groups(ctx: Context, account_id: str, campaign_id: str, product_ids: list[str],
                           business_account_id: str | None = None) -> dict[str, Any]:
    """Add products (FSN ids) to a campaign: Flipkart makes the ad groups itself, one per product category. For a
    draft campaign pass every product; for a live one only the new ones."""
    aid, base = _base(account_id, business_account_id)
    ids = _check_ids(product_ids)
    if not _ID.match(str(campaign_id or "")):
        raise ToolError("campaign_id comes from create_campaign or a report.")
    r = await c.json("POST", f"{base}/campaigns/{campaign_id}/adgroups", headers=_auth(), json={"productIds": ids}, retries=0)
    groups = r if isinstance(r, list) else (r.get("data") or [r])
    made = [{"level": "adset", "id": f"{campaign_id}/{g.get('id')}", "name": g.get("name"), "status": g.get("status"),
             "products": g.get("productCount")} for g in groups if isinstance(g, dict) and g.get("id")]
    return {"account_id": aid, "campaign_id": campaign_id, "created": made, "adsets": made}


if __name__ == "__main__":
    c.run()
