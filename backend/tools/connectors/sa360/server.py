"""Search Ads 360 connector (MCP server). Read-only.

Tools:
- list_accounts: the client accounts this login can reach (Search Ads 360 Reporting API:
  customers:listAccessibleCustomers, then the customer_client hierarchy under each one)
- run_report: performance by account, campaign, ad group (adset) or ad over a date range, for up to 50 accounts
  (searchAds360:search; synchronous)
- get_setup: campaigns, ad groups and ads as they are set up, in the shared setup shape (kit/setup.py) for QC

Accounts under a manager carry manager_id; reports send it as the login-customer-id header. Rows use venxr's
shared column names; cost comes in micros and is converted to the account currency.
"""
from __future__ import annotations

import asyncio
import os
import re
from datetime import date
from typing import Any

from kit import ApiError, Connector, Context, ToolError, current
from kit import describe as D
from kit import setup as S

BASE = os.getenv("SA360_BASE", "https://searchads360.googleapis.com").rstrip("/")
VERSION = os.getenv("SA360_API_VERSION", "v0")
MAX_ACCOUNTS = 50
_CID = re.compile(r"^\d{1,20}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _cid(v: Any) -> str:
    return str(v or "").replace("-", "").strip().removeprefix("customers/")


c = Connector("sa360", "Search Ads 360", account_key="account_id", normalize_account=_cid,
              instructions="Read-only access to Search Ads 360: client accounts and performance reports.")


def _url(path: str) -> str:
    return f"{BASE}/{VERSION}/{path.lstrip('/')}"


def _headers(login: str | None = None) -> dict[str, str]:
    h = {"Authorization": f"Bearer {current().token}"}
    if login:
        h["login-customer-id"] = login
    return h


async def _search(cid: str, query: str, login: str | None, max_rows: int, what: str | None = None) -> list[dict[str, Any]]:
    """Every page (up to max_rows). Never a silent partial: if time runs out with pages left, the call fails. `what`: a setup list whose cut
    must be said (kit.setup.cut)."""
    rows: list[dict[str, Any]] = []
    body: dict[str, Any] = {"query": query}
    for _ in range(500):
        page = await c.json("POST", _url(f"customers/{cid}/searchAds360:search"), headers=_headers(login), json=body)
        rows += page.get("results") or []
        tok = page.get("nextPageToken")
        if not tok or len(rows) >= max_rows:
            if tok and what and len(rows) >= max_rows:
                S.cut(what, max_rows)
            break
        if current().left() < 10:
            raise TimeoutError
        body = {"query": query, "pageToken": tok}
    return rows[:max_rows]


# ----------------------------------------------------------------------------- accounts
_TREE = ("SELECT customer_client.id, customer_client.descriptive_name, customer_client.currency_code, "
         "customer_client.time_zone, customer_client.status, customer_client.manager, customer_client.level, "
         "customer_client.hidden FROM customer_client")


@c.tool()
async def list_accounts(ctx: Context) -> dict[str, Any]:
    """Every Search Ads 360 client account this login can reach, directly or through a manager account."""
    body = await c.json("GET", _url("customers:listAccessibleCustomers"), headers=_headers())
    roots = [_cid(x) for x in body.get("resourceNames") or []]
    found: dict[str, dict[str, Any]] = {}
    sem = asyncio.Semaphore(4)

    async def per_root(root: str) -> list[dict[str, Any]]:
        async with sem:
            try:
                return await _search(root, _TREE, root, 20000)
            except ApiError as e:
                if e.status == 401:
                    raise
                current().notes.append(f"Account {root}: {e}")
                return []

    trees = await asyncio.gather(*(per_root(r) for r in roots[:200] if _CID.match(r)))
    for root, rows in zip([r for r in roots[:200] if _CID.match(r)], trees):
        for raw in rows:
            cc = raw.get("customerClient") or {}
            cid = _cid(cc.get("id"))
            if not _CID.match(cid) or cc.get("manager"):
                continue
            direct = cid == root
            if cid in found and not direct:
                continue                               # reachable directly or through an earlier manager already
            found[cid] = {"id": cid, "name": cc.get("descriptiveName"), "currency": cc.get("currencyCode"),
                          "timezone": cc.get("timeZone"), "status": cc.get("status"),
                          "manager_id": None if direct else root, "hidden": bool(cc.get("hidden"))}
    out = c.only_allowed(sorted(found.values(), key=lambda a: (str(a.get("manager_id") or ""), str(a.get("name")))))
    return {"accounts": out, "count": len(out)}


# ----------------------------------------------------------------------------- reports
_FROM = {"account": "customer", "campaign": "campaign", "adset": "ad_group", "ad": "ad_group_ad"}
_IDS = {"account": [],
        "campaign": ["campaign.id", "campaign.name", "campaign.status"],
        "adset": ["campaign.id", "campaign.name", "ad_group.id", "ad_group.name", "ad_group.status"],
        "ad": ["campaign.id", "campaign.name", "ad_group.id", "ad_group.name", "ad_group_ad.ad.id",
               "ad_group_ad.ad.name", "ad_group_ad.ad.type", "ad_group_ad.status"]}
_METRICS = ["metrics.cost_micros", "metrics.impressions", "metrics.clicks", "metrics.conversions",
            "metrics.conversions_value", "metrics.all_conversions", "metrics.all_conversions_value"]


def _f(v: Any) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _row(acct: dict[str, Any], raw: dict[str, Any], level: str, by_day: bool) -> dict[str, Any]:
    cust = raw.get("customer") or {}
    camp = raw.get("campaign") or {}
    ag = raw.get("adGroup") or {}
    aga = raw.get("adGroupAd") or {}
    ad = aga.get("ad") or {}
    m = raw.get("metrics") or {}
    row: dict[str, Any] = {"account_id": acct["id"], "account_name": cust.get("descriptiveName") or acct.get("name"),
                           "currency": cust.get("currencyCode") or acct.get("currency")}
    if by_day:
        row["date"] = (raw.get("segments") or {}).get("date")
    if level in ("campaign", "adset", "ad"):
        row.update(campaign_id=str(camp.get("id") or ""), campaign_name=camp.get("name"))
        if level == "campaign":
            row["campaign_status"] = camp.get("status")
    if level in ("adset", "ad"):
        row.update(adset_id=str(ag.get("id") or ""), adset_name=ag.get("name"))
        if level == "adset":
            row["adset_status"] = ag.get("status")
    if level == "ad":
        row.update(ad_id=str(ad.get("id") or ""), ad_name=ad.get("name") or "", ad_type=ad.get("type"),
                   ad_status=aga.get("status"))
    row.update(spend=round(_f(m.get("costMicros")) / 1e6, 2), impressions=int(_f(m.get("impressions"))),
               clicks=int(_f(m.get("clicks"))), conversions=round(_f(m.get("conversions")), 2),
               conversion_value=round(_f(m.get("conversionsValue")), 2),
               all_conversions=round(_f(m.get("allConversions")), 2),
               all_conversions_value=round(_f(m.get("allConversionsValue")), 2))
    return row


def _accounts(accounts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for a in accounts or []:
        if not isinstance(a, dict):
            raise ToolError("Pass the accounts as list_accounts returned them.")
        cid = c.allow(_cid(a.get("id")))
        mgr = _cid(a.get("manager_id")) or None
        if not _CID.match(cid) or (mgr and not _CID.match(mgr)):
            raise ToolError(f"'{a.get('id')}' isn't a valid Search Ads 360 customer id (digits only).")
        out[cid] = {**a, "id": cid, "manager_id": mgr}
    if not out:
        raise ToolError("Which accounts? Pass accounts from list_accounts.")
    if len(out) > MAX_ACCOUNTS:
        raise ToolError(f"Up to {MAX_ACCOUNTS} accounts per report.")
    return list(out.values())


@c.tool(deadline_arg="deadline")
async def run_report(ctx: Context, accounts: list[dict], start_date: str, end_date: str, level: str = "campaign",
                     by_day: bool = False, wait_s: float = 40, deadline: float | None = None) -> dict[str, Any]:
    """Performance for these accounts (the account dicts from list_accounts) at account, campaign, adset (ad
    group) or ad level, optionally per day. spend is cost in the account currency; conversions and
    conversion_value are Search Ads 360 conversions; all_conversions too. Synchronous: wait_s is not used."""
    accts = _accounts(accounts)
    if level not in _FROM:
        raise ToolError("level must be account, campaign, adset (ad group) or ad.")
    for d in (start_date, end_date):
        if not _DATE.match(str(d)):
            raise ToolError(f"'{d}' isn't a YYYY-MM-DD date.")
        try:
            date.fromisoformat(d)
        except ValueError:
            raise ToolError(f"'{d}' isn't a real date.") from None
    if start_date > end_date:
        raise ToolError("start_date is after end_date.")
    fields = ["customer.id", "customer.descriptive_name", "customer.currency_code"] + _IDS[level] + _METRICS
    if by_day:
        fields.append("segments.date")
    q = (f"SELECT {', '.join(fields)} FROM {_FROM[level]} "
         f"WHERE segments.date BETWEEN '{start_date}' AND '{end_date}'")  # nosec B608 - fixed fields, validated dates
    sem = asyncio.Semaphore(4)

    async def one(a: dict[str, Any]) -> list[dict[str, Any]]:
        async with sem:
            raw = await _search(a["id"], q, a["manager_id"], c.max_rows + 1)
        return [_row(a, r, level, by_day) for r in raw]

    rows = [r for part in await asyncio.gather(*(one(a) for a in accts)) for r in part]
    cur = {r.get("currency") for r in rows} if rows else {a.get("currency") for a in accts}
    return c.rows_out(rows, status="done", level=level, currency=cur.pop() if len(cur) == 1 and None not in cur else None)


# ----------------------------------------------------------------------------- setup (QC)
# Setup levels (kit/setup.py): campaign = campaign, adset = ad group, ad = ad group ad (id "<ad group>~<ad>").
# Review status comes from ad_group_ad.engine_status (the engine's own approval state; SA360 has no policy summary).
SA_STATUS = {"ACTIVE": "ENABLED", "PAUSED": "PAUSED", "REMOVED": "REMOVED"}
SA_REVIEW = {"AD_GROUP_AD_APPROVED": "APPROVED", "AD_GROUP_AD_ELIGIBLE": "APPROVED", "AD_GROUP_AD_SERVING": "APPROVED",
             "AD_GROUP_AD_DISAPPROVED": "REJECTED", "AD_GROUP_AD_INAPPROPRIATE_FOR_CAMPAIGN": "REJECTED",
             "AD_GROUP_AD_PARTIALLY_INVALID": "LIMITED", "AD_GROUP_AD_PENDING_REVIEW": "PENDING",
             "AD_GROUP_AD_UNDER_REVIEW": "PENDING", "AD_GROUP_AD_NOT_REVIEWED": "PENDING",
             "AD_GROUP_AD_MOBILE_URL_UNDER_REVIEW": "PENDING", "AD_GROUP_AD_ON_HOLD": "PENDING",
             "AD_GROUP_AD_TO_BE_ACTIVATED": "PENDING"}
SETUP_LABELS = {"campaign": "Campaign", "adset": "Ad group", "ad": "Ad"}


def _micros(v: Any) -> float | None:
    try:
        return round(int(v) / 1_000_000, 2) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _texts(items: Any) -> list[str]:
    return [str(x.get("text")) for x in items or [] if isinstance(x, dict) and x.get("text")]


def _where(statuses: set[str], field: str, ids: dict[str, list[str]]) -> str:
    g = sorted({SA_STATUS[s] for s in statuses if s in SA_STATUS})
    parts = [f"{field}.status IN ({', '.join(repr(x) for x in g)})"] if g else []
    parts += [f"{f} IN ({', '.join(vals)})" for f, vals in ids.items() if vals]
    return (" WHERE " + " AND ".join(parts)) if parts else ""


def _digits(vals: list[str] | None, what: str) -> list[str]:
    out = []
    for v in vals or []:
        v = str(v).split("~")[-1].strip()
        if not v.isdigit():
            raise ToolError(f"'{v}' isn't a valid {what} id.")
        out.append(v)
    return out


TARGETING_CHUNK = 500        # campaigns per campaign_criterion read: each read stays far below its row cap
CRITERIA_CAP = 20000
GEO_CHUNK = 500


async def _targeting(cid: str, login: str | None, campaign_ids: list[str]) -> dict[str, dict[str, list[str]]]:
    """Locations and languages per campaign (campaign_criterion; ad groups inherit them), read only for these campaigns. Locations are sorted
    into countries, regions and cities by their geo target constant. A campaign whose criteria were cut at the cap, or whose places couldn't be
    sorted, gets no places at all (unknown to QC: "not checked"), never a partial list that reads as "doesn't target X"."""
    rows: list[dict[str, Any]] = []
    unsure: set[str] = set()
    for i in range(0, len(campaign_ids), TARGETING_CHUNK):
        part = campaign_ids[i:i + TARGETING_CHUNK]
        got = await _search(cid, "SELECT campaign.id, campaign_criterion.type, campaign_criterion.negative, "
                                 "campaign_criterion.display_name, campaign_criterion.location.geo_target_constant, "
                                 "campaign_criterion.language.language_constant FROM campaign_criterion "
                                 "WHERE campaign_criterion.type IN ('LOCATION', 'LANGUAGE') "
                                 f"AND campaign.id IN ({', '.join(part)})", login, CRITERIA_CAP + 1)
        if len(got) > CRITERIA_CAP:
            unsure.update(part)
            current().notes.append(f"Locations of {len(part)} campaigns weren't all read (over {CRITERIA_CAP:,} targeting rows); "
                                   "their location rules are not checked.")
            continue
        rows += got
    geo = sorted({str((r.get("campaignCriterion") or {}).get("location", {}).get("geoTargetConstant"))
                  for r in rows if (r.get("campaignCriterion") or {}).get("location")})
    kinds: dict[str, tuple[str, str]] = {}
    lookup_failed = False
    for i in range(0, len(geo), GEO_CHUNK):
        q = ("SELECT geo_target_constant.resource_name, geo_target_constant.name, geo_target_constant.country_code, "
             "geo_target_constant.target_type FROM geo_target_constant WHERE geo_target_constant.resource_name IN ("
             + ", ".join(f"'{g}'" for g in geo[i:i + GEO_CHUNK]) + ")")
        try:
            found = await _search(cid, q, login, GEO_CHUNK)
        except ApiError as e:
            if e.status == 401:
                raise
            if not lookup_failed:
                current().notes.append(f"Location types couldn't be read ({e}); location rules on those campaigns are not checked.")
            lookup_failed = True
            continue
        for r in found:
            g = r.get("geoTargetConstant") or {}
            kinds[str(g.get("resourceName"))] = (str(g.get("targetType") or "").lower(),
                                                 str(g.get("countryCode") or g.get("name") or ""))
    out: dict[str, dict[str, list[str]]] = {}
    for r in rows:
        cc = r.get("campaignCriterion") or {}
        if cc.get("negative"):
            continue
        camp = str((r.get("campaign") or {}).get("id"))
        t = out.setdefault(camp, {"countries": [], "regions": [], "cities": [], "languages": []})
        name = str(cc.get("displayName") or "")
        if cc.get("type") == "LOCATION":
            got_kind = kinds.get(str((cc.get("location") or {}).get("geoTargetConstant")))
            if got_kind is None:
                unsure.add(camp)                                  # a place whose type is unknown: the campaign's places are unknown
                continue
            kind, code = got_kind
            if kind == "country":
                t["countries"].append(code or name)
            else:
                t["cities" if kind == "city" else "regions"].append(name)
        elif cc.get("type") == "LANGUAGE":
            t["languages"].append(name or str((cc.get("language") or {}).get("languageConstant", "")).rsplit("/", 1)[-1])
    for camp, t in out.items():
        if camp in unsure or not (t.get("countries") or t.get("regions") or t.get("cities")):
            for k in ("countries", "regions", "cities"):    # unknown, or no place set (Google then serves everywhere): never "targets none"
                t.pop(k, None)
    return out


# One level of an account at a time, for picking objects: (resource, its id, name and status fields, the parent's id).
LIST = {"campaign": ("campaign", "campaign.id", "campaign.name", "campaign.status", None),
        "adset": ("ad_group", "ad_group.id", "ad_group.name", "ad_group.status", "campaign.id"),
        "ad": ("ad_group_ad", "ad_group_ad.ad.id", "ad_group_ad.ad.name", "ad_group_ad.status", "ad_group.id")}
LIST_STATES = ("ENABLED", "PAUSED", "REMOVED")


def _get(row: dict[str, Any], field: str) -> Any:
    """A field of a search row ("ad_group_ad.ad.id" -> row["adGroupAd"]["ad"]["id"])."""
    v: Any = row
    for part in field.split("."):
        v = (v or {}).get(re.sub(r"_([a-z])", lambda m: m.group(1).upper(), part)) if isinstance(v, dict) else None
    return v


@c.tool()
async def list_objects(ctx: Context, account_id: str, level: str, parent_id: str | None = None,
                       search: str | None = None, statuses: list[str] | None = None, after: str | None = None,
                       manager_id: str | None = None, limit: int = 200) -> dict[str, Any]:
    """One level of a client account, one page at a time: campaigns, ad groups (level adset; parent_id: a campaign)
    or ads (level ad; parent_id: an ad group). Each item: id, name, status (ENABLED, PAUSED, REMOVED) and parent_id.
    search: part of a name. statuses keeps only those (default ENABLED and PAUSED). manager_id: the account's manager
    from list_accounts. Pass next_after back as after."""
    cid = c.allow(_cid(account_id))
    login = _cid(manager_id) or None
    if level not in LIST:
        raise ToolError("level must be campaign, adset (ad group) or ad.")
    res, id_f, name_f, status_f, parent_f = LIST[level]
    want = [str(v).upper() for v in statuses or ["ENABLED", "PAUSED"]]
    if any(v not in LIST_STATES for v in want):
        raise ToolError(f"statuses are among {', '.join(LIST_STATES)}.")
    fields = [id_f, name_f, status_f] + ([parent_f] if parent_f else [])
    where = [f"{status_f} IN ({', '.join(repr(v) for v in want)})"]
    if parent_id is not None:
        if parent_f is None:
            raise ToolError("Campaigns have no parent_id.")
        where.append(f"{parent_f} IN ({_digits([parent_id], 'parent')[0]})")
    text = (search or "").strip().replace("'", "").replace("%", "")[:100]
    if text:
        where.append(f"{name_f} LIKE '%{text}%'")
    q = f"SELECT {', '.join(fields)} FROM {res} WHERE " + " AND ".join(where)   # nosec B608 - fixed fields, checked values
    page = await c.json("POST", _url(f"customers/{cid}/searchAds360:search"), headers=_headers(login),
                        json={k: v for k, v in {"query": q, "pageSize": max(1, min(int(limit), 1000)),
                                                "pageToken": after}.items() if v not in (None, "")})
    items = [{"id": str(_get(r, id_f)), "name": _get(r, name_f) or "", "status": _get(r, status_f),
              "parent_id": str(_get(r, parent_f)) if parent_f and _get(r, parent_f) is not None else None}
             for r in page.get("results") or []]
    return {"account_id": cid, "level": level, "items": items, "next_after": page.get("nextPageToken") or None}


# What SA360 is for venxr (kit/describe.py): its levels, money unit and how list_objects lists them.
D.register(c, D.describe_answer(
    label="Search Ads 360", color="#4285f4", money="micros",
    paging={"cursor_out": "next_after", "cursor_in": "after"},
    levels=[{"key": "campaign", "label": "Campaign", "parent": None},
            {"key": "adset", "label": "Ad group", "parent": "campaign", "parent_field": "parent_id"},
            {"key": "ad", "label": "Ad", "parent": "adset", "parent_field": "parent_id"}],
    list_tool="list_objects",
    inputs={"account": "account_id", "level": "level", "parent": "parent_id", "search": "search",
            "statuses": "statuses", "cursor": "after"},
    items="items", status="status", active=["ENABLED"]))


@c.tool(deadline_arg="deadline")
async def get_setup(ctx: Context, account_id: str, levels: list[str] | None = None,
                    campaign_ids: list[str] | None = None, adset_ids: list[str] | None = None,
                    ad_ids: list[str] | None = None, statuses: list[str] | None = None, max_ads: int = 5000,
                    manager_id: str | None = None, deadline: float | None = None) -> dict[str, Any]:
    """Campaigns, ad groups (level adset) and ads of one client account as they are set up: status and engine
    status, channel, bidding, budgets, dates, locations and languages, final URLs with their suffix and tracking
    template, ad text and the engine's approval status. manager_id is the account's manager from list_accounts
    (sent as login-customer-id). The shared setup shape (kit/setup.py), for quality checks."""
    cid = c.allow(_cid(account_id))
    login = _cid(manager_id) or None
    if not _CID.match(cid) or (login and not _CID.match(login)):
        raise ToolError(f"'{account_id}' isn't a valid Search Ads 360 customer id (digits only).")
    lv, want = S.levels_arg(levels), S.statuses_arg(statuses)
    ids = {"campaign.id": _digits(campaign_ids, "campaign"), "ad_group.id": _digits(adset_ids, "ad group"),
           "ad_group_ad.ad.id": _digits(ad_ids, "ad")}
    cur = (await _search(cid, "SELECT customer.currency_code FROM customer", login, 1) or [{}])[0]
    currency = (cur.get("customer") or {}).get("currencyCode")
    camps: dict[str, dict[str, Any]] = {}
    groups: dict[str, dict[str, Any]] = {}
    camp_raw: dict[str, dict[str, Any]] = {}
    group_raw: dict[str, dict[str, Any]] = {}
    q = ("SELECT campaign.id, campaign.name, campaign.status, campaign.serving_status, "
         "campaign.advertising_channel_type, campaign.advertising_channel_sub_type, campaign.bidding_strategy_type, "
         "campaign.start_date, campaign.end_date, campaign.tracking_url_template, campaign.final_url_suffix, "
         "campaign.engine_id, campaign.network_settings.target_google_search, "
         "campaign.network_settings.target_search_network, campaign.network_settings.target_content_network, "
         "campaign.network_settings.target_partner_search_network, campaign_budget.amount_micros, "
         "campaign_budget.period FROM campaign" + _where(want, "campaign", {"campaign.id": ids["campaign.id"]}))
    for r in await _search(cid, q, login, 20000, "campaigns"):
        cp, b = r.get("campaign") or {}, r.get("campaignBudget") or {}
        ns = cp.get("networkSettings") or {}
        camp_raw[str(cp.get("id"))] = cp
        nets = [n for n, on in (("google_search", ns.get("targetGoogleSearch")), ("search", ns.get("targetSearchNetwork")),
                                ("display", ns.get("targetContentNetwork")),
                                ("search_partners", ns.get("targetPartnerSearchNetwork"))) if on]
        period = str(b.get("period") or "")
        camps[str(cp.get("id"))] = S.obj(
            "campaign", id=cp.get("id"), name=cp.get("name"), status=S.shared_status(cp.get("status")),
            delivery=str(cp.get("servingStatus") or "").upper() or None, objective=cp.get("advertisingChannelType"),
            bid_strategy=cp.get("biddingStrategyType"),
            daily_budget=_micros(b.get("amountMicros")) if period in ("DAILY", "FIXED_DAILY") else None,
            lifetime_budget=_micros(b.get("amountMicros")) if period == "CUSTOM_PERIOD" else None,
            start=str(cp.get("startDate") or "")[:10] or None, end=S.end_day(cp.get("endDate")),
            extra={"channel_type": cp.get("advertisingChannelType"), "channel_sub_type": cp.get("advertisingChannelSubType"),
                   "networks": nets, "engine_id": cp.get("engineId"), "budget_period": period or None,
                   "tracking_template": cp.get("trackingUrlTemplate"), "final_url_suffix": cp.get("finalUrlSuffix")})
    if ("adset" in lv or "ad" in lv) and camps:
        targeting = await _targeting(cid, login, list(camps)) if "adset" in lv and camps else {}
        q = ("SELECT campaign.id, ad_group.id, ad_group.name, ad_group.status, ad_group.engine_status, ad_group.type, "
             "ad_group.cpc_bid_micros, ad_group.start_date, ad_group.end_date, ad_group.language_code, "
             "ad_group.tracking_url_template, ad_group.final_url_suffix, ad_group.engine_id FROM ad_group"
             + _where(want, "ad_group", {"campaign.id": ids["campaign.id"], "ad_group.id": ids["ad_group.id"]}))
        for r in await _search(cid, q, login, 50000, "ad groups"):
            cp, ag = r.get("campaign") or {}, r.get("adGroup") or {}
            camp_id = str(cp.get("id"))
            if camp_id not in camps:
                continue
            group_raw[str(ag.get("id"))] = ag
            t = targeting.get(camp_id, {})
            groups[str(ag.get("id"))] = S.obj(
                "adset", id=ag.get("id"), name=ag.get("name"), campaign_id=camp_id,
                status=S.shared_status(ag.get("status")), delivery=str(ag.get("engineStatus") or "").upper() or None,
                objective=camps[camp_id].get("objective"), bid_strategy=camps[camp_id].get("bid_strategy"),
                bid_amount=_micros(ag.get("cpcBidMicros")),
                start=str(ag.get("startDate") or "")[:10] or camps[camp_id].get("start"),
                end=S.end_day(ag.get("endDate")) or camps[camp_id].get("end"),
                countries=t.get("countries"), regions=t.get("regions"), cities=t.get("cities"),
                languages=t.get("languages") or ([ag["languageCode"]] if ag.get("languageCode") else None),
                placements=(camps[camp_id].get("extra") or {}).get("networks"),
                extra={"ad_group_type": ag.get("type"), "engine_id": ag.get("engineId"),
                       "tracking_template": ag.get("trackingUrlTemplate"), "final_url_suffix": ag.get("finalUrlSuffix")})
    ads: list[dict[str, Any]] = []
    truncated = False
    if "ad" in lv and groups:
        q = ("SELECT campaign.id, ad_group.id, ad_group_ad.ad.id, ad_group_ad.ad.name, ad_group_ad.status, "
             "ad_group_ad.engine_status, ad_group_ad.engine_id, ad_group_ad.ad.type, ad_group_ad.ad.final_urls, "
             "ad_group_ad.ad.final_url_suffix, ad_group_ad.ad.tracking_url_template, ad_group_ad.ad.display_url, "
             "ad_group_ad.ad.responsive_search_ad.headlines, ad_group_ad.ad.responsive_search_ad.descriptions, "
             "ad_group_ad.ad.responsive_search_ad.path1, ad_group_ad.ad.responsive_search_ad.path2, "
             "ad_group_ad.ad.expanded_text_ad.headline, ad_group_ad.ad.expanded_text_ad.headline2, "
             "ad_group_ad.ad.expanded_text_ad.headline3, ad_group_ad.ad.expanded_text_ad.description1, "
             "ad_group_ad.ad.expanded_text_ad.description2, ad_group_ad.ad.expanded_text_ad.path1, "
             "ad_group_ad.ad.expanded_text_ad.path2, ad_group_ad.ad.text_ad.headline, "
             "ad_group_ad.ad.text_ad.description1, ad_group_ad.ad.text_ad.description2, "
             "ad_group_ad.ad.text_ad.display_url FROM ad_group_ad"
             + _where(want, "ad_group_ad", {"campaign.id": ids["campaign.id"], "ad_group.id": ids["ad_group.id"],
                                            "ad_group_ad.ad.id": ids["ad_group_ad.ad.id"]}))
        cap = max(1, min(int(max_ads or 5000), 50000))
        rows = await _search(cid, q, login, cap + 1)
        truncated = len(rows) > cap
        for r in rows[:cap]:
            ag_id = str((r.get("adGroup") or {}).get("id"))
            if ag_id not in groups:
                continue
            camp_id = groups[ag_id]["campaign_id"]
            aga = r.get("adGroupAd") or {}
            ad = aga.get("ad") or {}
            rsa, eta, ta = ad.get("responsiveSearchAd") or {}, ad.get("expandedTextAd") or {}, ad.get("textAd") or {}
            heads = _texts(rsa.get("headlines")) or [str(x) for x in (eta.get("headline"), eta.get("headline2"),
                                                                       eta.get("headline3"), ta.get("headline")) if x]
            descs = _texts(rsa.get("descriptions")) or [str(x) for x in (eta.get("description1"), eta.get("description2"),
                                                                         ta.get("description1"), ta.get("description2")) if x]
            path = "/".join(x for x in (rsa.get("path1") or eta.get("path1"), rsa.get("path2") or eta.get("path2")) if x)
            g, cp = group_raw.get(ag_id, {}), camp_raw.get(camp_id, {})
            eng = str(aga.get("engineStatus") or "").upper()
            ads.append(S.obj(
                "ad", id=f"{ag_id}~{ad.get('id')}", name=ad.get("name") or None, campaign_id=camp_id, adset_id=ag_id,
                status=S.shared_status(aga.get("status")), delivery=eng or None, review_status=SA_REVIEW.get(eng),
                format=str(ad.get("type") or "").lower() or None, headline=(heads or [None])[0],
                body=(descs or [None])[0], link_url=(ad.get("finalUrls") or [None])[0],
                url_parameters=ad.get("finalUrlSuffix") or g.get("finalUrlSuffix") or cp.get("finalUrlSuffix"),
                tracking_template=ad.get("trackingUrlTemplate") or g.get("trackingUrlTemplate")
                or cp.get("trackingUrlTemplate"),
                display_url=ad.get("displayUrl") or ta.get("displayUrl") or path or None,
                extra={"headlines": heads, "descriptions": descs, "ad_type": ad.get("type"),
                       "final_urls": ad.get("finalUrls") or [], "engine_id": aga.get("engineId")}))
    return S.setup_result("account_id", cid, currency=currency, labels=SETUP_LABELS,
                          campaigns=list(camps.values()) if "campaign" in lv else [],
                          adsets=list(groups.values()) if "adset" in lv else [], ads=ads, truncated=truncated)


def main() -> None:
    c.run(8000)


if __name__ == "__main__":
    main()
