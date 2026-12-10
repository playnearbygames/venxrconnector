"""DV360 discovery and metadata beyond the objects server.py reads: partners, finding objects by name, YouTube & Partners
ad groups and their ads, advertiser and ad group targeting, the advertiser audit, deals, Floodlight activities,
audiences of every kind, brand-safety lists, custom bidding, invoices, Structured Data File exports, saved Bid Manager
reports, the report field catalogue, the connection's health and Google's reach forecast (beta, allowlisted).

Every name used is from Google's DV360 API v4 and Bid Manager API v2 discovery documents. All tools read; none
changes an ad object. Tools register on the server's own instance through register(): the server runs as
`python -m dv360.server`, so importing it from here would load a second copy."""
from __future__ import annotations

import asyncio
import csv
import io
import os
import re
import zipfile
from types import ModuleType
from typing import Any

from kit import ApiError, Context, ToolError, current

ROW_CAP = 2000                   # objects one listing tool returns at most (it says when it was cut)
TOKENINFO = os.getenv("GOOGLE_TOKENINFO", "https://oauth2.googleapis.com/tokeninfo")

# Bid Manager v2 names checked against Google's filters-metrics reference: what list_report_fields offers.
REPORT_FIELDS: dict[str, dict[str, list[str]]] = {
    "STANDARD": {
        "dimensions": ["FILTER_ADVERTISER", "FILTER_ADVERTISER_NAME", "FILTER_ADVERTISER_CURRENCY", "FILTER_DATE",
                       "FILTER_WEEK", "FILTER_MONTH", "FILTER_QUARTER", "FILTER_YEAR", "FILTER_MEDIA_PLAN",
                       "FILTER_MEDIA_PLAN_NAME", "FILTER_INSERTION_ORDER", "FILTER_INSERTION_ORDER_NAME", "FILTER_LINE_ITEM",
                       "FILTER_LINE_ITEM_NAME", "FILTER_LINE_ITEM_TYPE", "FILTER_CREATIVE_ID", "FILTER_CREATIVE",
                       "FILTER_CREATIVE_SIZE", "FILTER_CREATIVE_WIDTH", "FILTER_CREATIVE_HEIGHT", "FILTER_DEVICE_TYPE",
                       "FILTER_OS", "FILTER_BROWSER", "FILTER_COUNTRY", "FILTER_REGION", "FILTER_REGION_NAME", "FILTER_CITY",
                       "FILTER_CITY_NAME", "FILTER_EXCHANGE_ID", "FILTER_EXCHANGE", "FILTER_INVENTORY_SOURCE",
                       "FILTER_INVENTORY_SOURCE_NAME", "FILTER_INVENTORY_SOURCE_TYPE", "FILTER_INVENTORY_DELIVERY_METHOD",
                       "FILTER_INVENTORY_COMMITMENT_TYPE", "FILTER_APP_URL", "FILTER_SITE_ID", "FILTER_PAGE_LAYOUT",
                       "FILTER_POSITION_IN_CONTENT", "FILTER_AGE", "FILTER_GENDER", "FILTER_DAY_OF_WEEK", "FILTER_TIME_OF_DAY",
                       "FILTER_AUDIENCE_LIST", "FILTER_AUDIENCE_LIST_TYPE", "FILTER_USER_LIST", "FILTER_FLOODLIGHT_ACTIVITY",
                       "FILTER_FLOODLIGHT_ACTIVITY_ID", "FILTER_TRUEVIEW_AD_GROUP", "FILTER_TRUEVIEW_AD_GROUP_ID",
                       "FILTER_TRUEVIEW_AD", "FILTER_TRUEVIEW_AD_GROUP_AD_ID", "FILTER_YOUTUBE_AD_VIDEO",
                       "FILTER_YOUTUBE_AD_VIDEO_ID"],
        "metrics": ["METRIC_IMPRESSIONS", "METRIC_BILLABLE_IMPRESSIONS", "METRIC_CLICKS", "METRIC_CTR",
                    "METRIC_TOTAL_CONVERSIONS", "METRIC_LAST_CLICKS", "METRIC_LAST_IMPRESSIONS",
                    "METRIC_CM360_POST_CLICK_REVENUE", "METRIC_CM360_POST_VIEW_REVENUE", "METRIC_REVENUE_ADVERTISER",
                    "METRIC_MEDIA_COST_ADVERTISER", "METRIC_TOTAL_MEDIA_COST_ADVERTISER", "METRIC_REVENUE_ECPM_ADVERTISER",
                    "METRIC_ACTIVE_VIEW_MEASURABLE_IMPRESSIONS", "METRIC_ACTIVE_VIEW_VIEWABLE_IMPRESSIONS",
                    "METRIC_ACTIVE_VIEW_PCT_MEASURABLE_IMPRESSIONS", "METRIC_ACTIVE_VIEW_PCT_VIEWABLE_IMPRESSIONS",
                    "METRIC_REVENUE_VIEWABLE_ECPM_ADVERTISER", "METRIC_RICH_MEDIA_VIDEO_PLAYS",
                    "METRIC_RICH_MEDIA_VIDEO_FIRST_QUARTILE_COMPLETES", "METRIC_RICH_MEDIA_VIDEO_MIDPOINTS",
                    "METRIC_RICH_MEDIA_VIDEO_THIRD_QUARTILE_COMPLETES", "METRIC_RICH_MEDIA_VIDEO_COMPLETIONS",
                    "METRIC_VIDEO_COMPLETION_RATE", "METRIC_TRUEVIEW_VIEWS", "METRIC_TRUEVIEW_VIEW_RATE",
                    "METRIC_TRUEVIEW_CPV_ADVERTISER"],
    },
    "REACH": {
        "dimensions": ["FILTER_ADVERTISER", "FILTER_ADVERTISER_NAME", "FILTER_ADVERTISER_CURRENCY", "FILTER_MEDIA_PLAN",
                       "FILTER_MEDIA_PLAN_NAME", "FILTER_INSERTION_ORDER", "FILTER_INSERTION_ORDER_NAME", "FILTER_LINE_ITEM",
                       "FILTER_LINE_ITEM_NAME"],
        "metrics": ["METRIC_UNIQUE_REACH_IMPRESSION_REACH", "METRIC_UNIQUE_REACH_AVERAGE_IMPRESSION_FREQUENCY",
                    "METRIC_UNIQUE_REACH_CLICK_REACH", "METRIC_UNIQUE_REACH_TOTAL_REACH",
                    "METRIC_UNIQUE_REACH_VIEWABLE_IMPRESSION_REACH", "METRIC_UNIQUE_REACH_INCREMENTAL_IMPRESSION_REACH",
                    "METRIC_UNIQUE_REACH_INCREMENTAL_TOTAL_REACH", "METRIC_UNIQUE_REACH_INCREMENTAL_CLICK_REACH",
                    "METRIC_UNIQUE_REACH_INCREMENTAL_VIEWABLE_IMPRESSION_REACH"],
    },
}
REPORT_TYPES = ("STANDARD", "YOUTUBE", "REACH", "UNIQUE_REACH_AUDIENCE", "FLOODLIGHT", "GRP",
                "YOUTUBE_PROGRAMMATIC_GUARANTEED", "INVENTORY_AVAILABILITY")     # Bid Manager's ReportType, deprecated ones left out


def register(c: Any, M: ModuleType) -> None:
    """Add this module's tools to `c`; `M` is the running server module (its helpers and constants)."""
    DV, DBM = M.DV, M.DBM

    def auth() -> dict[str, str]:
        return M._auth()

    async def paged(path: str, key: str, params: dict[str, Any], cap: int = ROW_CAP) -> tuple[list[dict[str, Any]], bool]:
        """Every page of a list (up to cap): (rows, cut)."""
        out: list[dict[str, Any]] = []
        tok = None
        while True:
            page = await c.json("GET", f"{DV}/v4/{path}", headers=auth(),
                                params={k: v for k, v in {**params, "pageToken": tok}.items() if v not in (None, "", [])})
            out += page.get(key) or []
            tok = page.get("nextPageToken")
            if not tok or len(out) >= cap:
                return out[:cap], bool(tok) or len(out) > cap
            if current().left() < 10:
                return out, True

    def status(v: Any) -> str:
        return str(v or "").removeprefix("ENTITY_STATUS_")

    def statuses_filter(statuses: list[str] | None, field: str = "entityStatus") -> str:
        words = [str(s).upper().removeprefix("ENTITY_STATUS_") for s in statuses or []]
        if any(not re.fullmatch(r"[A-Z_]{1,40}", w) for w in words):
            raise ToolError("statuses are words such as ACTIVE or PAUSED.")
        return "(" + " OR ".join(f'{field}="ENTITY_STATUS_{w}"' for w in words) + ")" if words else ""

    async def advertiser(aid: str) -> dict[str, Any]:
        return await c.json("GET", f"{DV}/v4/advertisers/{aid}", headers=auth())

    # ------------------------------------------------------------------ partners, finding and getting
    @c.tool()
    async def list_partners(ctx: Context) -> dict[str, Any]:
        """The DV360 partners this login can read: id, name, status, currency and time zone. Advertisers sit under a
        partner (list_advertisers lists them with theirs)."""
        rows, cut = await paged("partners", "partners", {"pageSize": 200})
        return {"partners": [{"partner_id": str(p.get("partnerId") or ""), "name": p.get("displayName"),
                              "status": status(p.get("entityStatus")),
                              "currency": (p.get("generalConfig") or {}).get("currencyCode"),
                              "timezone": (p.get("generalConfig") or {}).get("timeZone")} for p in rows], "truncated": cut}

    KINDS = {"campaign": ("campaigns", "campaignId"), "insertion_order": ("insertionOrders", "insertionOrderId"),
             "line_item": ("lineItems", "lineItemId"), "ad_group": ("adGroups", "adGroupId"),
             "ad_group_ad": ("adGroupAds", "adGroupAdId"), "creative": ("creatives", "creativeId")}

    @c.tool(deadline_arg="deadline")
    async def find_entities(ctx: Context, account_id: str, name: str, kinds: list[str] | None = None,
                            deadline: float | None = None) -> dict[str, Any]:
        """Objects of one advertiser by name: campaigns, insertion orders, line items, YouTube ad groups and ads, and
        creatives (kinds: any of those; default all). Exact names (letter case ignored) come first, then names
        containing every word asked; each with its kind, id, name, status and parent ids. Archived ones are left out."""
        aid = c.allow(account_id)
        q = str(name or "").strip().lower()
        if not q:
            raise ToolError("Pass the name (or part of it) to look for.")
        want = list(dict.fromkeys(kinds or KINDS))
        bad = [k for k in want if k not in KINDS]
        if bad:
            raise ToolError(f"kinds are among {', '.join(KINDS)}.")
        found: list[dict[str, Any]] = []
        cut = False

        async def one(kind: str) -> None:
            nonlocal cut
            path, idk = KINDS[kind]
            rows, more = await paged(f"advertisers/{aid}/{path}", path, {"pageSize": 100 if kind in ("insertion_order", "ad_group_ad") else 200})
            cut = cut or more
            for o in rows:
                nm = str(o.get("displayName") or "")
                if q == nm.lower() or all(w in nm.lower() for w in q.split()):
                    found.append({"kind": kind, "id": str(o.get(idk) or ""), "name": nm, "status": status(o.get("entityStatus")),
                                  "exact": q == nm.lower(), "account_id": aid,
                                  **{k: str(o[k]) for k in ("campaignId", "insertionOrderId", "lineItemId", "adGroupId")
                                     if o.get(k) and k != idk}})                  # its parents, never itself
        await asyncio.gather(*(one(k) for k in want))
        found.sort(key=lambda x: (not x["exact"], x["kind"], x["name"]))
        return {"account_id": aid, "matches": found[:500], "truncated": cut or len(found) > 500}

    @c.tool()
    async def get_entity(ctx: Context, account_id: str, kind: str, id: str) -> dict[str, Any]:
        """One object with every setting DV360 holds, of any kind: advertiser (id = the advertiser), campaign,
        insertion_order, line_item, ad_group, ad_group_ad or creative. Campaigns, insertion orders and line items come
        in the same shape as get_objects; creatives as get_creatives; ad groups and ads as list_ad_groups_and_ads."""
        aid = c.allow(account_id)
        oid = str(id or "").strip()
        if not re.fullmatch(r"\d{1,20}", oid):
            raise ToolError("id is a numeric DV360 id.")
        if kind == "advertiser":
            if oid != aid:
                raise ToolError("For kind advertiser, id is the advertiser itself.")
            return {"account_id": aid, "kind": kind, "object": await advertiser(aid)}
        if kind not in KINDS:
            raise ToolError(f"kind is advertiser or one of {', '.join(KINDS)}.")
        path, _ = KINDS[kind]
        try:
            raw = await c.json("GET", f"{DV}/v4/advertisers/{aid}/{path}/{oid}", headers=auth())
        except ApiError as e:
            if e.status == 404:
                raise ToolError(f"No {kind.replace('_', ' ')} {oid} in this advertiser.") from None
            raise
        level = {"campaign": "campaign", "insertion_order": "adset", "line_item": "ad"}.get(kind)
        obj = M._obj(level, aid, raw) if level else M._creative(raw) if kind == "creative" else _plain_group(raw, kind)
        return {"account_id": aid, "kind": kind, "object": obj}

    # ------------------------------------------------------------------ YouTube & Partners / Demand Gen
    def _plain_group(o: dict[str, Any], kind: str) -> dict[str, Any]:
        if kind == "ad_group":
            inv = o.get("adGroupInventoryControl") or {}
            return {"id": str(o.get("adGroupId") or ""), "name": o.get("displayName"), "status": status(o.get("entityStatus")),
                    "line_item_id": str(o.get("lineItemId") or ""),
                    "format": str(o.get("adGroupFormat") or "").removeprefix("AD_GROUP_FORMAT_"),
                    **M._bids(o.get("bidStrategy")),
                    "inventory": str(inv.get("adGroupInventoryStrategy") or "").removeprefix("AD_GROUP_INVENTORY_STRATEGY_")
                    or inv.get("selectedInventories") or None}
        fmt = next((k for k in ("inStreamAd", "nonSkippableAd", "bumperAd", "audioAd", "videoDiscoverAd", "videoPerformanceAd",
                                "mastheadAd", "demandGenVideoAd", "demandGenImageAd", "demandGenCarouselAd",
                                "demandGenProductAd", "displayVideoSourceAd") if o.get(k)), None)
        body = o.get(fmt) or {} if fmt else {}
        common = body.get("commonInStreamAttribute") or body
        pol = o.get("adPolicy") or {}
        return {"id": str(o.get("adGroupAdId") or ""), "name": o.get("displayName"), "status": status(o.get("entityStatus")),
                "ad_group_id": str(o.get("adGroupId") or ""), "format": fmt,
                "final_url": common.get("finalUrl") or body.get("callToActionFinalUrl"),
                "display_url": common.get("displayUrl"), "headlines": body.get("headlines") or
                ([common["actionHeadline"]] if common.get("actionHeadline") else []),
                "video_id": ((common.get("video") or {}).get("id")) or None,
                "policy_approval": str(pol.get("adPolicyApprovalStatus") or "") or None,
                "policy_review": str(pol.get("adPolicyReviewStatus") or "") or None,
                "ad_urls": [{"type": str(u.get("type") or "").removeprefix("AD_URL_TYPE_"), "url": u.get("url")}
                            for u in o.get("adUrls") or []]}

    @c.tool(deadline_arg="deadline")
    async def list_ad_groups_and_ads(ctx: Context, account_id: str, line_item_ids: list[str] | None = None,
                                     ad_group_ids: list[str] | None = None, statuses: list[str] | None = None,
                                     with_ads: bool = True, deadline: float | None = None) -> dict[str, Any]:
        """YouTube & Partners and Demand Gen ad groups (format, bid strategy, inventory) and, with with_ads, their ads
        (format, final and display URL, headlines, video, policy approval and review). line_item_ids or ad_group_ids
        keep only those; statuses: ACTIVE, PAUSED... (archived ones are left out unless asked)."""
        aid = c.allow(account_id)
        lis, ags = M._nums(line_item_ids, "line item"), M._nums(ad_group_ids, "ad group")
        head = statuses_filter(statuses)
        groups: list[dict[str, Any]] = []
        cut = False
        if ags:
            for f in M._by_ids("adGroupId", ags, head + " AND " if head else ""):
                rows, more = await paged(f"advertisers/{aid}/adGroups", "adGroups", {"pageSize": 200, "filter": f})
                groups, cut = groups + rows, cut or more
        elif lis:
            for f in M._by_ids("lineItemId", lis, head + " AND " if head else ""):
                rows, more = await paged(f"advertisers/{aid}/adGroups", "adGroups", {"pageSize": 200, "filter": f})
                groups, cut = groups + rows, cut or more
        else:
            groups, cut = await paged(f"advertisers/{aid}/adGroups", "adGroups", {"pageSize": 200, "filter": head})
        out: dict[str, Any] = {"account_id": aid, "ad_groups": [_plain_group(g, "ad_group") for g in groups]}
        if with_ads and groups:
            ads: list[dict[str, Any]] = []
            ids = [str(g.get("adGroupId")) for g in groups]
            for f in M._by_ids("adGroupId", ids, head + " AND " if head else ""):   # ads filter by ad group, never by line item
                rows, more = await paged(f"advertisers/{aid}/adGroupAds", "adGroupAds", {"pageSize": 100, "filter": f})
                ads, cut = ads + rows, cut or more
            out["ads"] = [_plain_group(a, "ad_group_ad") for a in ads]
        out["truncated"] = cut
        return out

    # ------------------------------------------------------------------ targeting beyond line items, audit
    @c.tool(deadline_arg="deadline")
    async def get_scope_targeting(ctx: Context, account_id: str, scope: str = "advertiser", ad_group_ids: list[str] | None = None,
                                  types: list[str] | None = None, deadline: float | None = None) -> dict[str, Any]:
        """What an advertiser targets for all its line items (scope advertiser: brand safety, sensitive categories,
        site and keyword exclusions set at the advertiser), or what YouTube ad groups target (scope ad_group, with
        ad_group_ids). Same shape as get_targeting: {id: {type: [{value, excluded, inherited, details}]}}; types keeps
        only those (TARGETING_TYPE_ prefix optional). Line items: get_targeting."""
        aid = c.allow(account_id)
        kinds = [str(t).upper().removeprefix("TARGETING_TYPE_") for t in types or []]
        if any(not re.fullmatch(r"[A-Z_]{1,40}", k) for k in kinds):
            raise ToolError("types are words such as GEO_REGION or BROWSER.")
        flt = " OR ".join(f'targetingType="TARGETING_TYPE_{k}"' for k in kinds)
        out: dict[str, dict[str, list[dict[str, Any]]]] = {}
        if scope == "advertiser":
            rows, _ = await paged(f"advertisers/{aid}:listAssignedTargetingOptions", "assignedTargetingOptions",
                                  {"pageSize": 5000, "filter": flt}, cap=20000)
            for r in rows:
                o = M._option(r)
                out.setdefault(aid, {}).setdefault(o["type"], []).append(o)
        elif scope == "ad_group":
            ids = M._nums(ad_group_ids, "ad group")
            if not ids or len(ids) > 500:
                raise ToolError("Pass 1 to 500 ad_group_ids.")
            for k in range(0, len(ids), 50):
                rows, _ = await paged(f"advertisers/{aid}/adGroups:bulkListAssignedTargetingOptions",
                                      "adGroupAssignedTargetingOptions",
                                      {"adGroupIds": ids[k:k + 50], "pageSize": 5000, "filter": flt}, cap=20000)
                for r in rows:
                    o = M._option(r.get("assignedTargetingOption") or {})
                    out.setdefault(str(r.get("adGroupId")), {}).setdefault(o["type"], []).append(o)
        else:
            raise ToolError("scope is advertiser or ad_group (line items: get_targeting).")
        return {"account_id": aid, "scope": scope, "targeting": out}

    @c.tool()
    async def audit_advertiser(ctx: Context, account_id: str) -> dict[str, Any]:
        """How many objects an advertiser uses, as DV360's audit counts them: campaigns, insertion orders and line
        items in use, ad group and campaign criteria, channels, negatively targeted channels and negative keyword
        lists. DV360 caps these per advertiser; the counts show how close one is."""
        aid = c.allow(account_id)
        a = await c.json("GET", f"{DV}/v4/advertisers/{aid}:audit", headers=auth())
        names = {"usedCampaignsCount": "campaigns_used", "usedInsertionOrdersCount": "insertion_orders_used",
                 "usedLineItemsCount": "line_items_used", "adGroupCriteriaCount": "ad_group_criteria",
                 "campaignCriteriaCount": "campaign_criteria", "channelsCount": "channels",
                 "negativelyTargetedChannelsCount": "negatively_targeted_channels",
                 "negativeKeywordListsCount": "negative_keyword_lists"}
        return {"account_id": aid, **{v: int(a[k]) if str(a.get(k) or "").isdigit() else None for k, v in names.items()}}

    # ------------------------------------------------------------------ deals, Floodlight, audiences, lists, bidding, invoices
    def money(m: Any) -> float | None:
        if not isinstance(m, dict):
            return None
        return round(int(m.get("units") or 0) + int(m.get("nanos") or 0) / 1e9, 2)

    @c.tool(deadline_arg="deadline")
    async def list_deals(ctx: Context, account_id: str, kind: str = "inventory_sources", statuses: list[str] | None = None,
                         deadline: float | None = None) -> dict[str, Any]:
        """The deals an advertiser can buy: kind inventory_sources (private deals, programmatic guaranteed, auction
        packages: deal id, exchange, publisher, type, commitment, delivery method, rate type and rate, units bought,
        dates, status), guaranteed_orders (publisher, status, default campaign) or inventory_source_groups.
        statuses keeps only those (ACTIVE, PAUSED, ARCHIVED)."""
        aid = c.allow(account_id)
        if kind == "inventory_sources":
            f = statuses_filter(statuses, "status.entityStatus")
            rows, cut = await paged("inventorySources", "inventorySources", {"advertiserId": aid, "pageSize": 200, "filter": f})
            items = [{"id": str(s.get("inventorySourceId") or ""), "name": s.get("displayName"), "deal_id": s.get("dealId"),
                      "exchange": str(s.get("exchange") or "").removeprefix("EXCHANGE_"), "publisher": s.get("publisherName"),
                      "type": str(s.get("inventorySourceType") or "").removeprefix("INVENTORY_SOURCE_TYPE_"),
                      "product_type": s.get("inventorySourceProductType"),
                      "commitment": str(s.get("commitment") or "").removeprefix("INVENTORY_SOURCE_COMMITMENT_"),
                      "delivery_method": str(s.get("deliveryMethod") or "").removeprefix("INVENTORY_SOURCE_DELIVERY_METHOD_"),
                      "rate_type": str((s.get("rateDetails") or {}).get("inventorySourceRateType") or "")
                      .removeprefix("INVENTORY_SOURCE_RATE_TYPE_"),
                      "rate": money((s.get("rateDetails") or {}).get("rate")),
                      "rate_currency": ((s.get("rateDetails") or {}).get("rate") or {}).get("currencyCode"),
                      "units_purchased": (s.get("rateDetails") or {}).get("unitsPurchased"),
                      "start_time": (s.get("timeRange") or {}).get("startTime"), "end_time": (s.get("timeRange") or {}).get("endTime"),
                      "status": status((s.get("status") or {}).get("entityStatus")),
                      "guaranteed_order_id": s.get("guaranteedOrderId")} for s in rows]
        elif kind == "guaranteed_orders":
            f = statuses_filter(statuses, "status.entityStatus")
            rows, cut = await paged("guaranteedOrders", "guaranteedOrders", {"advertiserId": aid, "pageSize": 200, "filter": f})
            items = [{"id": g.get("guaranteedOrderId"), "name": g.get("displayName"),
                      "exchange": str(g.get("exchange") or "").removeprefix("EXCHANGE_"), "publisher": g.get("publisherName"),
                      "status": status((g.get("status") or {}).get("entityStatus")),
                      "config_status": (g.get("status") or {}).get("configStatus"),
                      "default_campaign_id": g.get("defaultCampaignId"), "update_time": g.get("updateTime")} for g in rows]
        elif kind == "inventory_source_groups":
            rows, cut = await paged("inventorySourceGroups", "inventorySourceGroups", {"advertiserId": aid, "pageSize": 200})
            items = [{"id": str(g.get("inventorySourceGroupId") or ""), "name": g.get("displayName")} for g in rows]
        else:
            raise ToolError("kind is inventory_sources, guaranteed_orders or inventory_source_groups.")
        return {"account_id": aid, "kind": kind, "items": items, "truncated": cut}

    @c.tool()
    async def list_floodlight_activities(ctx: Context, account_id: str) -> dict[str, Any]:
        """The Floodlight activities (conversion tags) an advertiser counts: id, name, serving status and the
        advertisers using each. Read through the advertiser's Campaign Manager 360 Floodlight configuration (DV360's
        Floodlight group); an advertiser without one (DV360-only or third-party served) has none to list here."""
        aid = c.allow(account_id)
        a = await advertiser(aid)
        cm = (a.get("adServerConfig") or {}).get("cmHybridConfig") or {}
        group = str(cm.get("cmFloodlightConfigId") or "")
        if not group:
            raise ToolError("This advertiser isn't linked to Campaign Manager 360, so it has no Floodlight group to read.")
        rows, cut = await paged(f"floodlightGroups/{group}/floodlightActivities", "floodlightActivities",
                                {"partnerId": str(a.get("partnerId") or ""), "pageSize": 200})
        return {"account_id": aid, "floodlight_group_id": group, "truncated": cut,
                "activities": [{"id": str(x.get("floodlightActivityId") or ""), "name": x.get("displayName"),
                                "serving": str(x.get("servingStatus") or "").removeprefix("FLOODLIGHT_ACTIVITY_SERVING_STATUS_"),
                                "advertiser_ids": [str(i) for i in x.get("advertiserIds") or []]} for x in rows]}

    LISTS = {"channels": ("channels", "channelId"), "location_lists": ("locationLists", "locationListId"),
             "negative_keyword_lists": ("negativeKeywordLists", "negativeKeywordListId")}

    @c.tool(deadline_arg="deadline")
    async def list_brand_safety_lists(ctx: Context, account_id: str, kind: str = "channels", channel_id: str | None = None,
                                      deadline: float | None = None) -> dict[str, Any]:
        """An advertiser's lists used for brand safety and placement: kind channels (site and app lists, with how many
        line items target or exclude each), location_lists (regional or proximity) or negative_keyword_lists (with how
        many line items use each). channel_id: that channel's sites and apps."""
        aid = c.allow(account_id)
        if channel_id:
            cid = str(channel_id).strip()
            if not re.fullmatch(r"\d{1,20}", cid):
                raise ToolError("channel_id is a numeric id.")
            rows, cut = await paged(f"advertisers/{aid}/channels/{cid}/sites", "sites", {"pageSize": 10000}, cap=20000)
            return {"account_id": aid, "channel_id": cid, "sites": [s.get("urlOrAppId") for s in rows], "truncated": cut}
        if kind not in LISTS:
            raise ToolError(f"kind is one of {', '.join(LISTS)}.")
        path, idk = LISTS[kind]
        rows, cut = await paged(f"advertisers/{aid}/{path}", path, {"pageSize": 200})
        items = []
        for x in rows:
            item = {"id": str(x.get(idk) or ""), "name": x.get("displayName")}
            for k, v in (("positivelyTargetedLineItemCount", "line_items_targeting"),
                         ("negativelyTargetedLineItemCount", "line_items_excluding"),
                         ("targetedLineItemCount", "line_items_using"), ("locationType", "location_type")):
                if x.get(k) is not None:
                    item[v] = str(x[k]).removeprefix("TARGETING_LOCATION_TYPE_") if k == "locationType" else int(x[k])
            items.append(item)
        return {"account_id": aid, "kind": kind, "items": items, "truncated": cut}

    AUDIENCES = {"google": ("googleAudiences", "googleAudienceId", "googleAudienceType", "GOOGLE_AUDIENCE_TYPE_"),
                 "combined": ("combinedAudiences", "combinedAudienceId", None, ""),
                 "custom_list": ("customLists", "customListId", None, "")}

    @c.tool(deadline_arg="deadline")
    async def list_other_audiences(ctx: Context, account_id: str, kind: str = "google", search: str | None = None,
                                   deadline: float | None = None) -> dict[str, Any]:
        """Audiences beyond first-party and partner ones (list_audiences): kind google (Google's affinity, in-market,
        installed apps, life events...), combined or custom_list. search: names containing it."""
        aid = c.allow(account_id)
        if kind not in AUDIENCES:
            raise ToolError(f"kind is one of {', '.join(AUDIENCES)}.")
        path, idk, typek, prefix = AUDIENCES[kind]
        q = str(search or "").strip().replace('"', "")
        rows, cut = await paged(path, path, {"advertiserId": aid, "pageSize": 200,
                                             "filter": f'displayName:"{q}"' if q else ""})
        return {"account_id": aid, "kind": kind, "truncated": cut,
                "audiences": [{"id": str(x.get(idk) or ""), "name": x.get("displayName"),
                               **({"type": str(x.get(typek) or "").removeprefix(prefix)} if typek else {})} for x in rows]}

    @c.tool()
    async def list_custom_bidding(ctx: Context, account_id: str) -> dict[str, Any]:
        """Custom bidding algorithms this advertiser can use: id, name, type (script or rule based), status, the
        third-party optimisation partner (Scibids, Adelaide) and the advertisers it is shared with."""
        aid = c.allow(account_id)
        rows, cut = await paged("customBiddingAlgorithms", "customBiddingAlgorithms", {"advertiserId": aid, "pageSize": 200})
        return {"account_id": aid, "truncated": cut,
                "algorithms": [{"id": str(x.get("customBiddingAlgorithmId") or ""), "name": x.get("displayName"),
                                "type": str(x.get("customBiddingAlgorithmType") or ""), "status": status(x.get("entityStatus")),
                                "optimization_partner": x.get("thirdPartyOptimizationPartner"),
                                "shared_advertiser_ids": [str(i) for i in x.get("sharedAdvertiserIds") or []]} for x in rows]}

    @c.tool()
    async def list_invoices(ctx: Context, account_id: str, issue_month: str | None = None) -> dict[str, Any]:
        """An advertiser's DV360 invoices for one month (issue_month YYYYMM; default last month): number, type
        (invoice or credit), issue and due date, service dates, subtotal, tax and total (in the invoice currency),
        purchase order and the PDF link. Needs billing access in DV360."""
        aid = c.allow(account_id)
        m = str(issue_month or "").strip()
        if m and not re.fullmatch(r"\d{6}", m):
            raise ToolError("issue_month is YYYYMM, e.g. 202611.")
        rows, cut = await paged(f"advertisers/{aid}/invoices", "invoices", {"pageSize": 200, "issueMonth": m})

        def micros(v: Any) -> float | None:
            return round(int(v) / 1e6, 2) if str(v or "").lstrip("-").isdigit() else None
        return {"account_id": aid, "issue_month": m or None, "truncated": cut,
                "invoices": [{"id": x.get("invoiceId"), "name": x.get("displayName"),
                              "type": str(x.get("invoiceType") or "").removeprefix("INVOICE_TYPE_"),
                              "currency": x.get("currencyCode"), "issue_date": M._day(x.get("issueDate")),
                              "due_date": M._day(x.get("dueDate")),
                              "service_start": M._day((x.get("serviceDateRange") or {}).get("startDate")),
                              "service_end": M._day((x.get("serviceDateRange") or {}).get("endDate")),
                              "subtotal": micros(x.get("subtotalAmountMicros")), "tax": micros(x.get("totalTaxAmountMicros")),
                              "total": micros(x.get("totalAmountMicros")), "purchase_order": x.get("purchaseOrderNumber"),
                              "pdf_url": x.get("pdfUrl")} for x in rows]}

    # ------------------------------------------------------------------ Structured Data Files
    FILE_TYPES = ("CAMPAIGN", "INSERTION_ORDER", "LINE_ITEM", "AD_GROUP", "AD", "MEDIA_PRODUCT")
    _OP = re.compile(r"^sdfdownloadtasks/operations/[A-Za-z0-9_.-]{1,200}$")

    @c.tool(deadline_arg="deadline")
    async def export_sdf_snapshot(ctx: Context, account_id: str, file_types: list[str] | None = None,
                                  operation: str | None = None, max_rows: int = 200, wait_s: float = 40,
                                  deadline: float | None = None) -> dict[str, Any]:
        """A Structured Data File snapshot of an advertiser: every campaign, insertion order, line item, ad group or ad
        (file_types; default campaign, insertion order and line item) with every column DV360's SDF has. DV360 builds
        it in the background: {status: running, operation} is collected by calling again with that operation (same
        account). Each file comes back as its columns and up to max_rows rows (200; 2,000 at most)."""
        aid = c.allow(account_id)
        if operation:
            if not _OP.match(str(operation)):
                raise ToolError("operation isn't one this connector gave out.")
            name = str(operation)
        else:
            kinds = [str(t).upper().removeprefix("FILE_TYPE_") for t in file_types or ["CAMPAIGN", "INSERTION_ORDER", "LINE_ITEM"]]
            if any(k not in FILE_TYPES for k in kinds):
                raise ToolError(f"file_types are among {', '.join(FILE_TYPES)}.")
            op = await c.json("POST", f"{DV}/v4/sdfdownloadtasks", headers=auth(), retries=0,
                              json={"version": "SDF_VERSION_UNSPECIFIED", "advertiserId": aid,
                                    "parentEntityFilter": {"fileType": [f"FILE_TYPE_{k}" for k in kinds],
                                                           "filterType": "FILTER_TYPE_ADVERTISER_ID", "filterIds": [aid]}})
            name = str(op.get("name") or "")
            if not _OP.match(name):
                raise ToolError("DV360 didn't start the export.")
        stop = asyncio.get_running_loop().time() + min(current().left() - 15, max(0.0, float(wait_s)))
        while True:
            op = await c.json("GET", f"{DV}/v4/{name}", headers=auth())
            if op.get("done") or asyncio.get_running_loop().time() + M.POLL_S > stop:
                break
            await asyncio.sleep(M.POLL_S)
        if op.get("error"):
            raise ToolError(f"DV360 couldn't build the export: {(op['error'] or {}).get('message') or 'unknown error'}.")
        if not op.get("done"):
            return {"status": "running", "account_id": aid, "operation": name,
                    "note": "DV360 is still building this export. Collect it later with export_sdf_snapshot(operation)."}
        res = str((op.get("response") or {}).get("resourceName") or "")
        if not res:
            raise ToolError("DV360 finished the export but didn't say where to download it.")
        r = await c.request("GET", f"{DV}/download/{res}", headers=auth(), params={"alt": "media"})
        cap = max(1, min(int(max_rows), 2000))
        files = []
        with zipfile.ZipFile(io.BytesIO(r.content)) as z:
            for n in z.namelist():
                rows = list(csv.reader(io.StringIO(z.read(n).decode("utf-8-sig", errors="replace"))))
                head, body = (rows[0], rows[1:]) if rows else ([], [])
                files.append({"file": n, "columns": head, "row_count": len(body), "truncated": len(body) > cap,
                              "rows": [dict(zip(head, x)) for x in body[:cap]]})
        return {"status": "done", "account_id": aid, "files": files}

    # ------------------------------------------------------------------ saved Bid Manager reports, field catalogue
    def query_advertisers(q: dict[str, Any]) -> set[str]:
        return {str(f.get("value")) for f in (q.get("params") or {}).get("filters") or [] if f.get("type") == "FILTER_ADVERTISER"}

    def readable(q: dict[str, Any]) -> bool:
        """A saved report this person may see: it names its advertisers, and every one is switched on for venxr."""
        advs, allowed = query_advertisers(q), current().allowed
        return bool(advs) and (allowed is None or advs <= set(allowed))

    def plain_query(q: dict[str, Any]) -> dict[str, Any]:
        md, p = q.get("metadata") or {}, q.get("params") or {}
        return {"query_id": str(q.get("queryId") or ""), "title": md.get("title"), "type": p.get("type"),
                "advertiser_ids": sorted(query_advertisers(q)), "dimensions": p.get("groupBys") or [],
                "metrics": p.get("metrics") or [], "range": (md.get("dataRange") or {}).get("range"),
                "schedule": (q.get("schedule") or {}).get("frequency")}

    @c.tool(deadline_arg="deadline")
    async def list_saved_reports(ctx: Context, deadline: float | None = None) -> dict[str, Any]:
        """Reports saved in Bid Manager by this login (your team's, built in DV360): title, type, dimensions, metrics,
        date range and schedule. Only reports whose advertisers are all switched on for venxr are listed."""
        out, tok, seen = [], None, 0
        while True:
            page = await c.json("GET", f"{DBM}/v2/queries", headers=auth(),
                                params={"pageSize": 100, **({"pageToken": tok} if tok else {})})
            for q in page.get("queries") or []:
                seen += 1
                if readable(q):
                    out.append(plain_query(q))
            tok = page.get("nextPageToken")
            if not tok or current().left() < 10 or seen >= ROW_CAP:
                break
        return {"reports": out, "hidden": seen - len(out),
                "note": "Reports naming advertisers that aren't switched on for venxr (or none) are left out." if seen > len(out) else None}

    async def saved(qid: str) -> dict[str, Any]:
        if not re.fullmatch(r"\d{1,20}", str(qid or "")):
            raise ToolError("query_id is a numeric Bid Manager query id.")
        q = await c.json("GET", f"{DBM}/v2/queries/{qid}", headers=auth())
        if not readable(q):
            raise ToolError("This saved report covers advertisers that aren't switched on for venxr, so it can't be read here.")
        return q

    @c.tool(deadline_arg="deadline")
    async def run_saved_report(ctx: Context, query_id: str, start_date: str | None = None, end_date: str | None = None,
                               report_ref: str | None = None, wait_s: float = 40, deadline: float | None = None) -> dict[str, Any]:
        """Run a report saved in Bid Manager (list_saved_reports) as it is, for start_date..end_date (or its own range
        when none is given); the saved report isn't changed. Rows in venxr's shared column names where they map.
        {status: running, report_ref} is collected by calling again with that report_ref."""
        q = await saved(query_id)
        advs = query_advertisers(q)
        if report_ref:
            m = M._REF.match(str(report_ref))
            if not m or m.group(1) != str(query_id):
                raise ToolError("report_ref isn't one this connector gave out for this report.")
            return await M._wait(m.group(1), m.group(2), wait_s, advs, (), keep=True)
        body: dict[str, Any] = {}
        if start_date or end_date:
            if not (start_date and end_date):
                raise ToolError("Pass both start_date and end_date, or neither.")
            start = M._check_dates(start_date, end_date)
            body = {"dataRange": {"range": "CUSTOM_DATES", "customStartDate": M._ymd(start), "customEndDate": M._ymd(end_date)}}
        rep = await c.json("POST", f"{DBM}/v2/queries/{query_id}:run", headers=auth(), params={"synchronous": "false"}, json=body)
        rid = str((rep.get("key") or {}).get("reportId") or "")
        if not rid:
            raise ToolError("DV360 didn't start the report.")
        return await M._wait(str(query_id), rid, wait_s, advs, (), keep=True)       # the team's report stays

    @c.tool()
    async def list_report_runs(ctx: Context, query_id: str) -> dict[str, Any]:
        """The past runs of a report saved in Bid Manager: report id, state, dates covered and when it finished."""
        await saved(query_id)
        page = await c.json("GET", f"{DBM}/v2/queries/{query_id}/reports", headers=auth(),
                            params={"pageSize": 100, "orderBy": "key.reportId desc"})
        runs = []
        for r in page.get("reports") or []:
            md = r.get("metadata") or {}
            runs.append({"report_id": str((r.get("key") or {}).get("reportId") or ""),
                         "state": (md.get("status") or {}).get("state"), "finished": (md.get("status") or {}).get("finishTime"),
                         "start_date": M._day(md.get("reportDataStartDate")), "end_date": M._day(md.get("reportDataEndDate"))})
        return {"query_id": str(query_id), "runs": runs}

    @c.tool()
    async def list_report_fields(ctx: Context, report_type: str = "STANDARD") -> dict[str, Any]:
        """The Bid Manager dimensions (FILTER_...) and metrics (METRIC_...) venxr's reports use, checked against
        Google's reference, for a report type (STANDARD or REACH). Not every pair can be used together: a report
        DV360 refuses says why. Bid Manager's other types: YOUTUBE, UNIQUE_REACH_AUDIENCE, FLOODLIGHT, GRP,
        YOUTUBE_PROGRAMMATIC_GUARANTEED, INVENTORY_AVAILABILITY."""
        t = str(report_type or "STANDARD").upper()
        if t not in REPORT_TYPES:
            raise ToolError(f"report_type is one of {', '.join(REPORT_TYPES)}.")
        got = REPORT_FIELDS.get(t)
        return {"report_type": t, **(got or {"dimensions": [], "metrics": []}),
                "note": None if got else "venxr doesn't list this type's fields yet: build the report in DV360 and run it "
                                         "with run_saved_report."}

    # ------------------------------------------------------------------ health and Google's reach forecast
    @c.tool()
    async def health(ctx: Context) -> dict[str, Any]:
        """Whether this DV360 connection works: the login can read partners, the Google scopes it was given (DV360 and
        Bid Manager are both needed), when its token runs out, and this connector's version."""
        out: dict[str, Any] = {"connector": "dv360", "version": c.mcp.version if hasattr(c.mcp, "version") else None}
        try:
            page = await c.json("GET", f"{DV}/v4/partners", headers=auth(), params={"pageSize": 1})
            out["login"] = "works" if "partners" in page or page == {} else "answered"
        except ApiError as e:
            out["login"] = f"refused: {e}"
        try:
            info = await c.json("GET", TOKENINFO, params={"access_token": current().token}, retries=0)
            scopes = str(info.get("scope") or "").split()
            out.update(scopes=scopes, token_expires_in_s=int(info.get("expires_in") or 0) or None,
                       dv360_scope="https://www.googleapis.com/auth/display-video" in scopes,
                       reporting_scope="https://www.googleapis.com/auth/doubleclickbidmanager" in scopes)
        except ApiError:
            out["scopes"] = None
        return out

    GENDERS = {"male": "GENDER_MALE", "female": "GENDER_FEMALE", "unknown": "GENDER_UNKNOWN"}
    DEVICES = {"computer": "DEVICE_TYPE_COMPUTER", "smart_phone": "DEVICE_TYPE_SMART_PHONE", "tablet": "DEVICE_TYPE_TABLET",
               "connected_tv": "DEVICE_TYPE_CONNECTED_TV", "connected_device": "DEVICE_TYPE_CONNECTED_DEVICE"}

    @c.tool(deadline_arg="deadline")
    async def reach_forecast(ctx: Context, account_id: str, products: list[dict[str, Any]] | None = None,
                             duration_days: int = 28, location_ids: list[str] | None = None, age_range: str | None = None,
                             genders: list[str] | None = None, devices: list[str] | None = None,
                             min_effective_frequency: int | None = None, plannable: str | None = None,
                             location_id: str | None = None, deadline: float | None = None) -> dict[str, Any]:
        """Google's reach forecast for YouTube and Google inventory (DV360 API beta: only allowlisted logins; others
        are told so). plannable: what can be planned first: locations, or products (with location_id). Then
        products = [{code: a plannable product code, budget: in the advertiser currency}] over duration_days with
        location_ids, age_range (e.g. 18_34), genders (male, female) and devices (computer, smart_phone, tablet,
        connected_tv) gives a reach curve: per budget step, reach, on-target reach, impressions, views and cost."""
        aid = c.allow(account_id)
        base = f"{DV}/v4/advertisers/{aid}/reachForecast"
        try:
            if plannable == "locations":
                got = await c.json("GET", f"{base}:retrievePlannableLocations", headers=auth())
                return {"account_id": aid, "locations": [{"id": x.get("plannableLocationId"), "name": x.get("displayName"),
                                                          "type": x.get("geoRegionType"), "region_code": x.get("regionCode")}
                                                         for x in got.get("plannableLocations") or []]}
            if plannable == "products":
                if not location_id:
                    raise ToolError("Pass location_id (from plannable locations).")
                got = await c.json("GET", f"{base}:retrievePlannableProducts", headers=auth(),
                                   params={"plannableLocationId": str(location_id)})
                return {"account_id": aid, "products": [{"code": x.get("plannableProductCode"), "name": x.get("displayName"),
                                                         "about": x.get("plannableProductDescription")}
                                                        for x in got.get("productMetadata") or []]}
            if plannable:
                raise ToolError("plannable is locations or products.")
            planned = []
            for p in products or []:
                try:
                    planned.append({"plannableProductCode": str(p["code"]), "budgetMicros": str(int(float(p["budget"]) * 1_000_000))})
                except (KeyError, TypeError, ValueError):
                    raise ToolError("Each product is {code, budget}.") from None
            if not planned:
                raise ToolError("Pass products: [{code, budget}] (plannable products lists the codes).")
            a = await advertiser(aid)
            target: dict[str, Any] = {}
            if location_ids:
                target["plannableLocationIds"] = [str(x) for x in location_ids]
            if age_range:
                target["ageRange"] = "PLANNABLE_AGE_RANGE_" + str(age_range).upper().removeprefix("PLANNABLE_AGE_RANGE_")
            if genders:
                target["genders"] = [GENDERS.get(str(g).lower(), str(g)) for g in genders]
            if devices:
                target["devices"] = [DEVICES.get(str(d).lower(), str(d)) for d in devices]
            body = {"plannedProducts": planned, "currencyCode": (a.get("generalConfig") or {}).get("currencyCode"),
                    "campaignDuration": {"durationDays": max(1, min(int(duration_days), 90))}, "targeting": target,
                    **({"minEffectiveFrequency": int(min_effective_frequency)} if min_effective_frequency else {})}
            got = await c.json("POST", f"{base}:generateReachForecast", headers=auth(), json=body, retries=0)
        except ApiError as e:
            if e.status in (403, 404):
                raise ToolError("Google's reach forecast isn't available to this login: the DV360 API offers it in beta, to "
                                "allowlisted users only. Ask your Google contact to allowlist it.") from None
            raise
        curve = []
        for f in (got.get("reachCurve") or {}).get("reachForecasts") or []:
            fc = f.get("forecast") or {}
            curve.append({"cost": round(int(f.get("costMicros") or 0) / 1e6, 2),
                          **{k: int(fc[v]) if str(fc.get(v) or "").isdigit() else None for k, v in
                             (("reach", "totalReach"), ("on_target_reach", "onTargetReach"), ("impressions", "totalImpressions"),
                              ("on_target_impressions", "onTargetImpressions"), ("views", "trueviewViews"),
                              ("viewable_impressions", "viewableImpressions"))}})
        aud = got.get("onTargetAudienceMetrics") or {}
        return {"account_id": aid, "curve": curve, "census_audience": aud.get("censusAudienceSize"),
                "youtube_audience": aud.get("youtubeAudienceSize"),
                "note": "Google's forecast for YouTube and Google inventory (beta), not a promise of delivery."}

