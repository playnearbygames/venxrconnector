"""ChatGPT Ads connector (MCP server). OpenAI Advertiser API v1 (developers.openai.com/ads, OpenAPI 2.3.0).

An Advertiser API key is made in Ads Manager > Settings and covers ONE ad account; it arrives as X-Platform-Token.
An agency holds a key per client, each its own connection in venxr.

Tools:
- list_accounts: the ad account(s) this key reads (id, name, currency, time zone, status, review)
- run_report: delivery and outcomes by account, campaign, ad group or ad over a date range, in venxr's shared
  column names; optional segment (country, device, platform, product)
- get_setup: campaigns, ad groups and ads as they are set up, in the shared setup shape (kit/setup.py) for QC
- get_changes: the account's audit log (who changed what, when)
- writable_fields / get_objects / update_objects: approved changes to live objects (status, name, budgets, bid, dates)
- create_campaign / create_ad_group / create_ad: new objects, always created paused

venxr's levels in OpenAI's names: adset = ad group. Budgets and bids are micros of the account's currency
(1,000,000 = one unit); reports are in major units. A null metric means "not available", never zero.
"""
from __future__ import annotations

import json
import os
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from kit import ApiError, Connector, Context, ToolError, current, short
from kit import describe as D
from kit import setup as S

API = os.getenv("OPENAI_ADS_API_URL", "https://api.ads.openai.com").rstrip("/") + "/v1"
PAGE = 100
MAX_PAGES = 200
HISTORY_DAYS = 365                # delivery reporting covers the most recent 365 days
_ID = re.compile(r"^[A-Za-z0-9_\-]{1,80}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MICRO = 1_000_000

c = Connector("chatgpt_ads", "ChatGPT Ads", account_key="account_id",
              instructions="ChatGPT Ads (OpenAI Advertiser API): the ad account, performance reports, campaign "
                           "setup, the audit log, and approved changes and new campaigns, ad groups and ads.")

LEVEL = {"account": "ad_account", "campaign": "campaign", "adset": "ad_group", "ad": "ad"}
PATH = {"campaign": "campaigns", "adset": "ad_groups", "ad": "ads"}
SEGMENTS = ("country", "device", "platform", "product")
STATUS = {"ACTIVE": "ACTIVE", "PAUSED": "PAUSED", "ARCHIVED": "REMOVED"}
REVIEW = {"approved": "APPROVED", "in_review": "PENDING", "rejected": "REJECTED"}
LABELS = {"campaign": "Campaign", "adset": "Ad group", "ad": "Ad"}
# what an approved change may touch, per level, by kind (modules/ads/live.py); money in micros
CHOICE = {"choice": ["ACTIVE", "PAUSED", "ARCHIVED"]}
WRITABLE = {
    "campaign": {"status": CHOICE, "name": "text", "daily_budget": "money", "lifetime_budget": "money",
                 "end_time": "time"},
    "adset": {"status": CHOICE, "name": "text", "bid": "money"},     # the max bid, or a conversions campaign's CPA target
    "ad": {"status": CHOICE, "name": "text", "link_url": "text"},
}


def _auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {current().token}"}


def _units(micros: Any) -> float | None:
    try:
        return None if micros in (None, "") else round(int(micros) / MICRO, 2)
    except (TypeError, ValueError):
        return None


def _day(epoch: Any, tz: str | None) -> str | None:
    try:
        return datetime.fromtimestamp(int(epoch), ZoneInfo(tz or "UTC")).date().isoformat()
    except Exception:  # noqa: BLE001 - an unknown zone or a bad stamp: no date rather than a wrong one
        return None


# ----------------------------------------------------------------------------- the account
async def _me() -> dict[str, Any]:
    """The ad account this key belongs to (one request per tool call)."""
    call = current()
    got = getattr(call, "_account", None)
    if got is None:
        a = await c.json("GET", f"{API}/ad_account", headers=_auth())
        review = a.get("review") or {}
        got = {"id": str(a.get("id")), "name": a.get("account_name") or a.get("name"), "currency": a.get("currency_code"),
               "timezone": a.get("timezone"), "status": str(a.get("status") or "").upper() or None,
               "url": a.get("url"), "brand": a.get("brand_name"), "review_status": REVIEW.get(review.get("status")),
               "review_reason": review.get("reason")}
        call._account = got                       # type: ignore[attr-defined]
    return got


async def _mine(account_id: Any) -> dict[str, Any]:
    """The key's account, after checking it is the one asked for and switched on."""
    aid = c.allow(account_id)
    me = await _me()
    if me["id"] != aid:
        raise ToolError(f"This API key is for {me['name'] or me['id']} ({me['id']}), not {aid}. Each ChatGPT Ads key "
                        "covers one ad account.")
    return me


@c.tool()
async def list_accounts(ctx: Context) -> dict[str, Any]:
    """The ad account this API key reads: id, name, currency, time zone, status, website and brand review status.
    A key covers one ad account."""
    out = c.only_allowed([await _me()])
    return {"accounts": out, "count": len(out)}


async def _list(path: str, params: dict[str, Any] | None = None, cap: int = PAGE * MAX_PAGES) -> list[dict[str, Any]]:
    """Every item of a cursor-paged list (after = the last id while has_more)."""
    out: list[dict[str, Any]] = []
    after = None
    for _ in range(MAX_PAGES):
        q = {**(params or {}), "limit": PAGE, **({"after": after} if after else {})}
        page = await c.json("GET", f"{API}/{path}", headers=_auth(), params=q)
        out += [x for x in page.get("data") or [] if isinstance(x, dict)]
        after = page.get("last_id")
        if not page.get("has_more") or not after or len(out) >= cap:
            return out[:cap]
    S.cut(path.rsplit("/", 1)[-1], len(out))
    return out


# ----------------------------------------------------------------------------- reports
def _dates(start_date: str, end_date: str) -> tuple[date, date]:
    if not (_DATE.match(str(start_date)) and _DATE.match(str(end_date))):
        raise ToolError("start_date and end_date are YYYY-MM-DD.")
    s, u = date.fromisoformat(start_date), date.fromisoformat(end_date)
    if u < s:
        raise ToolError("end_date is before start_date.")
    oldest = datetime.now(timezone.utc).date() - timedelta(days=HISTORY_DAYS)
    if s < oldest:
        raise ToolError(f"ChatGPT Ads reports go back {HISTORY_DAYS} days; the earliest start is {oldest.isoformat()}.")
    return s, u


def _row(me: dict[str, Any], level: str, by_day: bool, segment: str | None, raw: dict[str, Any]) -> dict[str, Any]:
    row: dict[str, Any] = {"account_id": me["id"], "account_name": me["name"], "currency": me["currency"]}
    if by_day:
        rt = str(raw.get("readable_time") or "")
        row["date"] = rt[:10] if _DATE.match(rt[:10]) else _day(raw.get("start_time"), raw.get("timezone") or me["timezone"])
    if level != "account":
        row.update(campaign_id=raw.get("campaign_id"), campaign_name=raw.get("campaign_name"))
    if level in ("adset", "ad"):
        row.update(adset_id=raw.get("ad_group_id"), adset_name=raw.get("ad_group_name"))
    if level == "ad":
        row.update(ad_id=raw.get("ad_id"), ad_name=raw.get("ad_name"))
    p = f"{segment}_" if segment else ""
    if segment:
        seg = raw.get(segment)
        row[segment] = (seg.get("name") or seg.get("id")) if isinstance(seg, dict) else (raw.get(f"{segment}_name") or seg)
    row["spend"] = round(float(raw.get(f"{p}spend") or 0), 2)
    row["impressions"] = int(raw.get(f"{p}impressions") or 0)
    row["clicks"] = int(raw.get(f"{p}clicks") or 0)
    if not segment:                               # outcomes are reported for the entity, not per segment
        row["conversions"] = int(raw.get("conversions") or 0)
        sales = raw.get("order_created_attributed_sales")
        row["conversion_value"] = None if sales is None else round(float(sales), 2)
    return row


@c.tool(deadline_arg="deadline")
async def run_report(ctx: Context, accounts: list[dict], start_date: str, end_date: str, level: str = "campaign",
                     by_day: bool = False, segment: str | None = None, attribution_window_days: int | None = None,
                     wait_s: float = 40, deadline: float | None = None) -> dict[str, Any]:
    """Performance of this key's ad account over a date range (account time zone), optionally per day. level:
    account, campaign, adset (ad group) or ad. Columns use venxr's shared names: spend (account currency),
    impressions, clicks, conversions (goal conversions from clicks and views in the attribution window) and
    conversion_value (attributed purchase value; null when not available). segment: country, device, platform or
    product splits delivery (spend, impressions, clicks) by it. attribution_window_days: 7, 14 or 30 (default 30)."""
    if level not in LEVEL:
        raise ToolError("level must be account, campaign, adset (ad group) or ad.")
    if segment is not None and segment not in SEGMENTS:
        raise ToolError(f"segment must be one of {', '.join(SEGMENTS)}.")
    if attribution_window_days not in (None, 7, 14, 30):
        raise ToolError("attribution_window_days must be 7, 14 or 30.")
    ids = [str((a or {}).get("id") or "") for a in accounts or []]
    if len(ids) != 1:
        raise ToolError("Pass exactly one account: each ChatGPT Ads key covers one ad account.")
    me = await _mine(ids[0])
    s, u = _dates(start_date, end_date)
    names = {"account": [], "campaign": ["campaign_id", "campaign_name"],
             "adset": ["campaign_id", "campaign_name", "ad_group_id", "ad_group_name"],
             "ad": ["campaign_id", "campaign_name", "ad_group_id", "ad_group_name", "ad_id", "ad_name"]}[level]
    p = f"{segment}." if segment else ""
    fields = names + (["readable_time"] if by_day else []) + [f"{p}impressions", f"{p}clicks", f"{p}spend"]
    fields += ([f"{segment}.name"] if segment else ["conversions", "order_created_attributed_sales"])
    params: list[tuple[str, str]] = [
        ("aggregation_level", LEVEL[level]), ("time_granularity", "daily" if by_day else "none"),
        ("time_ranges[]", json.dumps({"type": "date_range", "since": s.isoformat(), "until": u.isoformat(),
                                      "timezone": me["timezone"] or "UTC"})),
        ("limit", str(PAGE))]
    params += [("fields[]", f) for f in fields]
    if segment:
        params.append(("segments[]", segment))
    if attribution_window_days:
        params.append(("attribution_window_days", str(attribution_window_days)))
    rows: list[dict[str, Any]] = []
    after = None
    for _ in range(MAX_PAGES):
        q = params + ([("after", after)] if after else [])
        page = await c.json("GET", f"{API}/ad_account/insights", headers=_auth(), params=q)
        rows += [_row(me, level, by_day, segment, x) for x in page.get("data") or [] if isinstance(x, dict)]
        after = page.get("last_id")
        if not page.get("has_more") or not after or len(rows) > c.max_rows:
            break
    return c.rows_out(rows, status="done", account_id=me["id"])


# ----------------------------------------------------------------------------- setup (QC)
def _status(raw: Any) -> str | None:
    return S.shared_status(raw, STATUS)


def _issues(o: dict[str, Any]) -> list[str]:
    return [str(i.get("code")) for i in o.get("serving_issues") or [] if i.get("code")]


def _delivery(o: dict[str, Any], status: str | None) -> str | None:
    issues = _issues(o)
    return "LIMITED" if issues and status == "ACTIVE" else status


def _campaign(o: dict[str, Any], tz: str | None) -> dict[str, Any]:
    st = _status(o.get("status"))
    budget, t = o.get("budget") or {}, o.get("targeting") or {}
    loc = t.get("locations") or {}
    return S.obj("campaign", id=o.get("id"), name=o.get("name"), status=st, delivery=_delivery(o, st),
                 objective=o.get("objective") or o.get("bidding_type"), bid_strategy=o.get("bidding_type"),
                 daily_budget=_units(budget.get("daily_spend_limit_micros")),
                 lifetime_budget=_units(budget.get("lifetime_spend_limit_micros")),
                 start=_day(o.get("start_time"), tz) if o.get("start_time") else None,
                 end=_day(o.get("end_time"), tz) if o.get("end_time") else None,
                 extra={"mode": o.get("mode"), "countries": loc.get("countries") or [],
                        "platforms": (t.get("platforms") or {}).get("included") or [],
                        "conversion_events": o.get("conversion_event_setting_ids") or [],
                        "url_parameters": (o.get("landing_page_configuration") or {}).get("query_string_template"),
                        "serving_issues": _issues(o)})


def _template(o: dict[str, Any]) -> str | None:
    return (o.get("landing_page_configuration") or {}).get("query_string_template") or None


def _adset(o: dict[str, Any], campaign_id: str) -> dict[str, Any]:
    st = _status(o.get("status"))
    bid = o.get("bidding_config") or {}
    return S.obj("adset", id=o.get("id"), name=o.get("name"), status=st, delivery=_delivery(o, st),
                 campaign_id=campaign_id, bid_strategy=bid.get("strategy"), bid_amount=_units(bid.get("max_bid_micros")),
                 extra={"context_hints": o.get("context_hints") or [], "billing_event": bid.get("billing_event_type"),
                        "product_feed": (o.get("product_set") or {}).get("product_feed_id"),
                        "url_parameters": (o.get("landing_page_configuration") or {}).get("query_string_template"),
                        "serving_issues": _issues(o)})


def _ad(o: dict[str, Any], campaign_id: str, adset_id: str, inherited: str | None = None) -> dict[str, Any]:
    """inherited: the URL-parameter template of its ad group, else its campaign, used when the ad sets none of its own (ChatGPT applies the
    nearest one), so a rule on its UTMs reads what the ad really carries."""
    st = _status(o.get("status"))
    cr, review = o.get("creative") or {}, o.get("review") or {}
    return S.obj("ad", id=o.get("id"), name=o.get("name"), status=st, delivery=_delivery(o, st),
                 campaign_id=campaign_id, adset_id=adset_id,
                 review_status=REVIEW.get(o.get("review_status") or review.get("status")),
                 format=cr.get("type"), headline=cr.get("title"), body=cr.get("body"), link_url=cr.get("target_url"),
                 url_parameters=(o.get("landing_page_configuration") or {}).get("query_string_template") or inherited,
                 extra={"review_reason": review.get("reason"), "price": cr.get("price"),
                        "images": len(cr.get("images") or []) or (1 if cr.get("file_id") or cr.get("image_url") else 0),
                        "serving_issues": _issues(o)})


# One level of the account at a time, for picking objects: (list, the filter naming the parent).
LIST = {"campaign": ("campaigns", None), "adset": ("ad_groups", "campaign_id"), "ad": ("ads", "ad_group_id")}


@c.tool()
async def list_objects(ctx: Context, account_id: str, level: str, parent_id: str | None = None,
                       statuses: list[str] | None = None, after: str | None = None, limit: int = 100) -> dict[str, Any]:
    """One level of the ad account, one page at a time: campaigns, ad groups (level adset; parent_id: a campaign) or
    ads (level ad; parent_id: an ad group, which ads need). Each item: id, name, status (ACTIVE, PAUSED, ARCHIVED)
    and parent_id. statuses keeps only those. Pass next_after back as after."""
    await _mine(account_id)
    if level not in LIST:
        raise ToolError("level must be campaign, adset (ad group) or ad.")
    path, by = LIST[level]
    if parent_id is not None and by is None:
        raise ToolError("Campaigns have no parent_id.")
    if level != "campaign" and not parent_id:
        raise ToolError(f"{'Ad groups' if level == 'adset' else 'Ads'} are listed per parent: give parent_id.")
    q = {"limit": max(1, min(int(limit), PAGE)), **({by: str(parent_id)} if parent_id else {}),
         **({"after": after} if after else {})}
    page = await c.json("GET", f"{API}/{path}", headers=_auth(), params=q)
    want = {str(v).upper() for v in statuses or []}
    items = [{"id": str(o.get("id")), "name": o.get("name") or "", "status": str(o.get("status") or "").upper(),
              "parent_id": str(parent_id) if parent_id else None}
             for o in page.get("data") or [] if isinstance(o, dict) and o.get("id")
             and (not want or str(o.get("status") or "").upper() in want)]
    nxt = page.get("last_id") if page.get("has_more") else None
    return {"account_id": c.allow(account_id), "level": level, "items": items, "next_after": nxt or None}


# What ChatGPT Ads is for venxr (kit/describe.py): its levels, money unit and how list_objects lists them.
D.register(c, D.describe_answer(
    label="ChatGPT Ads", color="#10a37f", money="micros",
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
    """Campaigns, ad groups (level adset) and ads as they are set up: status, serving issues, objective, budgets
    (major units), schedule, bid, context hints, creative text, landing page, URL parameters and review status."""
    me = await _mine(account_id)
    want, keep = S.levels_arg(levels), S.statuses_arg(statuses)
    cset, gset, aset = (set(map(str, x or [])) for x in (campaign_ids, adset_ids, ad_ids))
    inc = {"include[]": "serving_issues"}
    camps = [o for o in await _list("campaigns", inc) if not cset or str(o.get("id")) in cset]
    camps = [o for o in camps if S.keep(_status(o.get("status")), keep)]
    out_c = [_campaign(o, me["timezone"]) for o in camps]
    by_id = {str(o.get("id")): o for o in camps}
    out_g: list[dict[str, Any]] = []
    out_a: list[dict[str, Any]] = []
    truncated = False
    if "adset" in want or "ad" in want:
        group_reads = await S.bounded(camps, lambda co: _list("ad_groups", {**inc, "campaign_id": str(co.get("id"))}), 5)
        pairs: list[tuple[str, dict[str, Any]]] = []
        for co, raw in zip(camps, group_reads):
            cid = str(co.get("id"))
            groups = [g for g in raw if (not gset or str(g.get("id")) in gset) and S.keep(_status(g.get("status")), keep)]
            out_g += [_adset(g, cid) for g in groups]
            pairs += [(cid, g) for g in groups]
        if "ad" in want:
            ad_reads = await S.bounded(pairs, lambda p: _list("ads", {**inc, "ad_group_id": str(p[1].get("id"))}, cap=max_ads + 1), 5)
            for (cid, g), raw in zip(pairs, ad_reads):
                if len(out_a) >= max_ads:
                    truncated = True
                    break
                gid = str(g.get("id"))
                ads = [a for a in raw if (not aset or str(a.get("id")) in aset) and S.keep(_status(a.get("status")), keep)]
                up = _template(g) or _template(by_id.get(cid) or {})
                out_a += [_ad(a, cid, gid, up) for a in ads]
        if len(out_a) > max_ads:
            out_a, truncated = out_a[:max_ads], True
    return S.setup_result("account_id", me["id"], currency=me["currency"], labels=LABELS,
                          campaigns=out_c if "campaign" in want else [], adsets=out_g if "adset" in want else [],
                          ads=out_a if "ad" in want else [], truncated=truncated)


@c.tool()
async def get_changes(ctx: Context, account_id: str, start_date: str | None = None, end_date: str | None = None,
                      campaign_id: str | None = None, limit: int = 200) -> dict[str, Any]:
    """The ad account's audit log, newest first: when, who, which object and what changed. Dates are YYYY-MM-DD
    in the account's time zone."""
    me = await _mine(account_id)
    q: dict[str, Any] = {"order": "desc"}
    tz = ZoneInfo(me["timezone"] or "UTC")
    if start_date:
        q["start_time"] = int(datetime.combine(date.fromisoformat(start_date), datetime.min.time(), tz).timestamp())
    if end_date:
        q["end_time"] = int(datetime.combine(date.fromisoformat(end_date) + timedelta(days=1), datetime.min.time(),
                                             tz).timestamp())
    if campaign_id:
        q["campaign_id"] = campaign_id
    items = await _list("audit_logs", q, cap=max(1, min(int(limit), 1000)))
    return {"account_id": me["id"], "changes": items, "count": len(items)}


# ----------------------------------------------------------------------------- changes (approved on a card)
def _check_level(level: str) -> str:
    if level not in PATH:
        raise ToolError("level must be campaign, adset (ad group) or ad.")
    return PATH[level]


def _check_ids(ids: list[Any]) -> list[str]:
    out = list(dict.fromkeys(str(i).strip() for i in ids or []))
    if not out or len(out) > 100 or any(not _ID.match(i) for i in out):
        raise ToolError("Pass 1 to 100 object ids.")
    return out


def _obj(level: str, account_id: str, o: dict[str, Any], tz: str | None = None) -> dict[str, Any]:
    out = {"id": str(o.get("id")), "account_id": account_id, "name": o.get("name") or "",
           "status": str(o.get("status") or "").upper()}
    if level == "campaign":
        b = o.get("budget") or {}
        end = o.get("end_time")
        out.update(daily_budget=b.get("daily_spend_limit_micros"), lifetime_budget=b.get("lifetime_spend_limit_micros"),
                   end_time=datetime.fromtimestamp(int(end), ZoneInfo(tz or "UTC")).strftime("%Y-%m-%dT%H:%M:%S")
                   if end else None)
    elif level == "adset":
        out["bid"] = (o.get("bidding_config") or {}).get("max_bid_micros")
    else:
        out.update(link_url=(o.get("creative") or {}).get("target_url"), review_status=o.get("review_status"))
    return out


@c.tool()
async def writable_fields(ctx: Context) -> dict[str, Any]:
    """What venxr may change per level (adset = ad group). Money is in micros of the account's currency."""
    return {"levels": WRITABLE, "money_unit": MICRO}


@c.tool()
async def get_objects(ctx: Context, account_id: str, level: str, ids: list[str]) -> dict[str, Any]:
    """Campaigns, ad groups (level adset) or ads as they are now."""
    me = await _mine(account_id)
    path, want = _check_level(level), _check_ids(ids)
    objects, errors = [], {}
    for i in want:
        try:
            objects.append(_obj(level, me["id"], await c.json("GET", f"{API}/{path}/{i}", headers=_auth(), retries=1),
                                me["timezone"]))
        except ApiError as e:
            errors[i] = {"message": "not found in this ad account" if e.status == 404 else short(e)}
    return {"objects": objects, "errors": errors}


async def _change(path: str, level: str, oid: str, params: dict[str, Any], tz: str | None) -> None:
    body: dict[str, Any] = {}
    if params.get("name") is not None:
        body["name"] = str(params["name"])
    if level == "campaign":
        budget = {k: int(params[p]) for p, k in (("daily_budget", "daily_spend_limit_micros"),
                                                 ("lifetime_budget", "lifetime_spend_limit_micros"))
                  if params.get(p) not in (None, "")}
        if budget:
            body["budget"] = budget
        if params.get("end_time"):                # a day (its last second) or a date-time, in the account's time zone
            end = str(params["end_time"])
            at = datetime.fromisoformat(end if len(end) > 10 else end + "T23:59:59")
            body["end_time"] = int((at if at.tzinfo else at.replace(tzinfo=ZoneInfo(tz or "UTC"))).timestamp())
    elif level == "adset" and params.get("bid") not in (None, ""):
        now = await c.json("GET", f"{API}/{path}/{oid}", headers=_auth(), retries=1)
        body["bidding_config"] = {**(now.get("bidding_config") or {}), "max_bid_micros": int(params["bid"])}
    elif level == "ad" and params.get("link_url"):
        now = await c.json("GET", f"{API}/{path}/{oid}", headers=_auth(), retries=1)
        body["creative"] = {**(now.get("creative") or {}), "target_url": str(params["link_url"])}
    if body:
        await c.json("POST", f"{API}/{path}/{oid}", headers=_auth(), json=body, retries=1)
    status = str(params.get("status") or "").upper()
    if status:                                    # status has its own endpoints; done last, so a new budget is in first
        verb = {"ACTIVE": "activate", "PAUSED": "pause", "ARCHIVED": "archive"}[status]
        await c.json("POST", f"{API}/{path}/{oid}/{verb}", headers=_auth(), retries=1)


@c.write_tool()
async def update_objects(ctx: Context, account_id: str, level: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    """Change campaigns, ad groups or ads: items = [{id, params: {field: value}}] with fields from writable_fields
    (money in micros). Each item succeeds or fails on its own."""
    me = await _mine(account_id)
    path = _check_level(level)
    items = list(items or [])[:50]
    _check_ids([i.get("id") for i in items])
    results = []
    for it in items:
        oid, params = str(it.get("id")), dict(it.get("params") or {})
        bad = sorted(set(params) - set(WRITABLE[level]))
        if bad:
            results.append({"id": oid, "ok": False, "error": f"can't change {', '.join(bad)}"})
            continue
        if str(params.get("status") or "ACTIVE").upper() not in ("ACTIVE", "PAUSED", "ARCHIVED"):
            results.append({"id": oid, "ok": False, "error": "status must be ACTIVE, PAUSED or ARCHIVED"})
            continue
        try:
            await _change(path, level, oid, params, me["timezone"])
            results.append({"id": oid, "ok": True})
        except (ApiError, TypeError, ValueError) as e:
            results.append({"id": oid, "ok": False, "error": short(e)})
    return {"results": results}


# ----------------------------------------------------------------------------- new objects (approved on a card)
def _key(prefix: str, *parts: Any) -> dict[str, str]:
    """An Idempotency-Key from what is being made: a retry of the same request never makes a second object."""
    import hashlib
    raw = json.dumps([prefix, *parts], sort_keys=True, default=str)
    return {**_auth(), "Idempotency-Key": f"venxr-{hashlib.sha256(raw.encode()).hexdigest()[:40]}"}


# What venxr may create, by level and field kind (the same kinds as writable_fields). Each is one write tool.
CREATABLE = {
    "campaign": {"tool": "create_campaign", "required": ["name"],
                 "about": "A new campaign, created paused.",
                 "fields": {"name": "text", "bidding_type": {"choice": ["CLICKS", "IMPRESSIONS", "CONVERSIONS"]},
                            "daily_budget": "money", "lifetime_budget": "money", "countries": "set",
                            "start_time": "time", "end_time": "time", "conversion_event_setting_ids": "set",
                            "extra": "json"},
                 "notes": "Needs daily_budget or lifetime_budget. countries: ISO codes (IN, US). CONVERSIONS bidding "
                          "needs one conversion event setting id. extra: other fields of the Create Campaign body "
                          "(targeting, landing_page_configuration, mode, product_feed_id)."},
    "adset": {"tool": "create_ad_group", "required": ["campaign_id", "name", "bid"],
              "about": "A new ad group in a campaign, created paused.",
              "fields": {"campaign_id": "text", "name": "text", "bid": "money", "context_hints": "set",
                         "strategy": {"choice": ["FIXED_BID"]}, "extra": "json"},
              "notes": "bid: the most to pay per click (the CPA target in a conversions campaign). context_hints: "
                       "short phrases describing when the ad is relevant."},
    "ad": {"tool": "create_ad", "required": ["ad_group_id", "name", "title", "body", "target_url"],
           "about": "A new ad in an ad group, created paused; creating it sends its creative for review.",
           "fields": {"ad_group_id": "text", "name": "text", "title": "text", "body": "text", "target_url": "text",
                      "image_url": "text", "file_id": "text", "creative_type": {"choice": ["CHAT_CARD"]},
                      "extra": "json"},
           "notes": "target_url: https only. image_url: a public image, at least 640 x 640 (uploaded first), or "
                    "file_id of one already uploaded."},
}


@c.tool()
async def live_creatable_fields(ctx: Context) -> dict[str, Any]:
    """What venxr may create per level (adset = ad group), and each field's kind. Money is in micros."""
    return {"levels": CREATABLE, "money_unit": MICRO}


def _at(value: str, tz: ZoneInfo, end: bool = False) -> int:
    """A day (its first second, or its last for an end) or a date-time, in the account's time zone, as epoch."""
    v = str(value)
    at = datetime.fromisoformat(v if len(v) > 10 else v + ("T23:59:59" if end else "T00:00:00"))
    return int((at if at.tzinfo else at.replace(tzinfo=tz)).timestamp())


@c.write_tool()
async def create_campaign(ctx: Context, account_id: str, name: str, bidding_type: str = "clicks",
                          daily_budget: int | None = None, lifetime_budget: int | None = None,
                          countries: list[str] | None = None, start_time: str | None = None,
                          end_time: str | None = None, conversion_event_setting_ids: list[str] | None = None,
                          extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """A new campaign, created paused. bidding_type: clicks, impressions or conversions (conversions needs one
    conversion event setting). Budgets are micros of the account currency; one of daily_budget / lifetime_budget is
    needed. countries: ISO codes to target. start_time / end_time: YYYY-MM-DD (or a date-time) in the account's
    time zone. extra: other fields of the Create Campaign body (targeting, landing_page_configuration, mode,
    product_feed_id)."""
    me = await _mine(account_id)
    bidding_type = str(bidding_type or "clicks").lower()
    if not str(name or "").strip():
        raise ToolError("A campaign needs a name.")
    if daily_budget in (None, 0) and lifetime_budget in (None, 0):
        raise ToolError("Give a daily_budget or a lifetime_budget (micros).")
    tz = ZoneInfo(me["timezone"] or "UTC")
    body: dict[str, Any] = {**(extra or {}), "name": name.strip(), "status": "paused", "bidding_type": bidding_type,
                            "budget": {k: int(v) for k, v in (("daily_spend_limit_micros", daily_budget),
                                                              ("lifetime_spend_limit_micros", lifetime_budget)) if v}}
    if countries:
        t = dict(body.get("targeting") or {})
        t["locations"] = {**(t.get("locations") or {}), "countries": [str(x).upper() for x in countries]}
        body["targeting"] = t
    try:
        if start_time:
            body["start_time"] = _at(start_time, tz)
        if end_time:
            body["end_time"] = _at(end_time, tz, end=True)
    except ValueError:
        raise ToolError("start_time and end_time are YYYY-MM-DD or an ISO date-time.") from None
    if conversion_event_setting_ids:
        body["conversion_event_setting_ids"] = list(conversion_event_setting_ids)
    o = await c.json("POST", f"{API}/campaigns", headers=_key("campaign", me["id"], body), json=body, retries=1)
    made = _obj("campaign", me["id"], o, me["timezone"])
    return {"account_id": me["id"], "created": [{"level": "campaign", **made}], "campaign": made}


@c.write_tool()
async def create_ad_group(ctx: Context, account_id: str, campaign_id: str, name: str, bid: int,
                          context_hints: list[str] | None = None, strategy: str = "fixed_bid",
                          extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """A new ad group in a campaign, created paused. bid: micros (the max bid per click, or the CPA target in a
    conversions campaign). context_hints: short phrases describing when the ad is relevant. extra: other fields
    of the Create Ad Group body (product_set, landing_page_configuration, custom audience bid multipliers)."""
    me = await _mine(account_id)
    if not _ID.match(str(campaign_id or "")) or not str(name or "").strip():
        raise ToolError("An ad group needs its campaign_id and a name.")
    body = {**(extra or {}), "campaign_id": campaign_id, "name": name.strip(), "status": "paused",
            "context_hints": [str(h) for h in context_hints or []],
            "bidding_config": {**((extra or {}).get("bidding_config") or {}), "billing_event_type": "click",
                               "strategy": str(strategy or "fixed_bid").lower(), "max_bid_micros": int(bid)}}
    o = await c.json("POST", f"{API}/ad_groups", headers=_key("ad_group", me["id"], body), json=body, retries=1)
    made = {**_obj("adset", me["id"], o), "campaign_id": campaign_id}
    return {"account_id": me["id"], "created": [{"level": "adset", **made}], "adset": made}


@c.write_tool()
async def create_ad(ctx: Context, account_id: str, ad_group_id: str, name: str, title: str, body: str,
                    target_url: str, image_url: str | None = None, file_id: str | None = None,
                    creative_type: str = "chat_card", extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """A new ad in an ad group, created paused; creating it sends its creative for review. image_url: a public
    image (at least 640 x 640) that is uploaded first, or file_id of one already uploaded. extra: other fields of
    the creative (price, file_ids for several images)."""
    me = await _mine(account_id)
    if not _ID.match(str(ad_group_id or "")) or not all(str(x or "").strip() for x in (name, title, body, target_url)):
        raise ToolError("An ad needs its ad_group_id, a name, a title, body text and a target_url.")
    if not str(target_url).lower().startswith("https://"):
        raise ToolError("target_url must be an https:// address.")
    if image_url and not file_id:
        up = await c.json("POST", f"{API}/upload", headers=_auth(), json={"image_url": image_url}, retries=1)
        file_id = up.get("file_id") or up.get("id")
    creative = {**(extra or {}), "type": str(creative_type or "chat_card").lower(), "title": title.strip(), "body": body.strip(),
                "target_url": target_url.strip(), **({"file_id": file_id} if file_id else {})}
    req = {"ad_group_id": ad_group_id, "name": name.strip(), "status": "paused", "creative": creative}
    o = await c.json("POST", f"{API}/ads", headers=_key("ad", me["id"], req), json=req, retries=1)
    made = {**_obj("ad", me["id"], o), "adset_id": ad_group_id}
    return {"account_id": me["id"], "created": [{"level": "ad", **made}], "ad": made}


if __name__ == "__main__":
    c.run()
