"""DV360 reads that complete the API's read side: what is inside a list (a location list's places, a negative keyword
list's keywords, a deal group's deals, a channel's sites, partner-wide channels and exclusions), YouTube ad assets
and the assets linked to line items and ad groups, custom bidding scripts and rules, the targeting catalogue (search
places, look up any targeting option by name), the people with access to an advertiser, Google audiences and lists
the reach forecast can plan, and lookalike audiences (API v5).

Every name used is from Google's DV360 API v4 / v5 discovery documents. All tools read. Tools register on the
server's own instance through register() (see catalog.py)."""
from __future__ import annotations

import re
from types import ModuleType
from typing import Any

from kit import ApiError, Context, ToolError, current

CAP = 5000
YT_ASSETS = {"sitelink": "YOUTUBE_ASSET_TYPE_SITELINK", "location": "YOUTUBE_ASSET_TYPE_LOCATION",
             "affiliate_location": "YOUTUBE_ASSET_TYPE_AFFILIATE_LOCATION"}
SEARCHABLE = {"GEO_REGION": ("geoRegionSearchTerms", "geoRegionQuery"), "POI": ("poiSearchTerms", "poiQuery"),
              "BUSINESS_CHAIN": ("businessChainSearchTerms", "businessChainQuery")}


def register(c: Any, M: ModuleType) -> None:
    """Add this module's tools to `c`; `M` is the running server module (its helpers and constants)."""
    DV = M.DV

    def auth() -> dict[str, str]:
        return M._auth()

    async def paged(url: str, key: str, params: dict[str, Any], cap: int = CAP) -> tuple[list[dict[str, Any]], bool]:
        out: list[dict[str, Any]] = []
        tok = None
        while True:
            page = await c.json("GET", url, headers=auth(),
                                params={k: v for k, v in {**params, "pageToken": tok}.items() if v not in (None, "", [])})
            out += page.get(key) or []
            tok = page.get("nextPageToken")
            if not tok or len(out) >= cap or current().left() < 10:
                return out[:cap], bool(tok) or len(out) > cap

    def num(v: Any, what: str) -> str:
        s = str(v or "").strip()
        if not re.fullmatch(r"\d{1,20}", s):
            raise ToolError(f"{what} is a numeric DV360 id.")
        return s

    async def partner_of(aid: str) -> str:
        a = await c.json("GET", f"{DV}/v4/advertisers/{aid}", headers=auth())
        return str(a.get("partnerId") or "")

    def option_value(o: dict[str, Any]) -> tuple[str, Any]:
        det = next((v for k, v in o.items() if k.endswith("Details") and isinstance(v, dict)), {}) or {}
        name = det.get("displayName") or next((v for k, v in det.items() if isinstance(v, str)), None)
        return str(name or ""), det

    # ------------------------------------------------------------------ what is inside a list
    @c.tool(deadline_arg="deadline")
    async def list_contents(ctx: Context, account_id: str, kind: str, id: str, deadline: float | None = None) -> dict[str, Any]:
        """What is inside one of an advertiser's lists: kind location_list (its places, as targeting option ids:
        search_targeting_options names them), negative_keyword_list (its keywords), inventory_source_group (the deals
        in it) or channel (its sites and apps). id: the list (list_brand_safety_lists / list_deals give them)."""
        aid = c.allow(account_id)
        lid = num(id, "id")
        if kind == "location_list":
            rows, cut = await paged(f"{DV}/v4/advertisers/{aid}/locationLists/{lid}/assignedLocations", "assignedLocations",
                                    {"pageSize": 200})
            items = [{"targeting_option_id": str(x.get("targetingOptionId") or "")} for x in rows]
        elif kind == "negative_keyword_list":
            rows, cut = await paged(f"{DV}/v4/advertisers/{aid}/negativeKeywordLists/{lid}/negativeKeywords", "negativeKeywords",
                                    {"pageSize": 1000})
            items = [{"keyword": x.get("keywordValue")} for x in rows]
        elif kind == "inventory_source_group":
            rows, cut = await paged(f"{DV}/v4/inventorySourceGroups/{lid}/assignedInventorySources", "assignedInventorySources",
                                    {"advertiserId": aid, "pageSize": 100})
            items = [{"inventory_source_id": str(x.get("inventorySourceId") or "")} for x in rows]
        elif kind == "channel":
            rows, cut = await paged(f"{DV}/v4/advertisers/{aid}/channels/{lid}/sites", "sites", {"pageSize": 10000})
            items = [{"site": x.get("urlOrAppId")} for x in rows]
        else:
            raise ToolError("kind is location_list, negative_keyword_list, inventory_source_group or channel.")
        return {"account_id": aid, "kind": kind, "id": lid, "count": len(items), "items": items, "truncated": cut}

    @c.tool(deadline_arg="deadline")
    async def list_partner_brand_safety(ctx: Context, account_id: str, channel_id: str | None = None,
                                        deadline: float | None = None) -> dict[str, Any]:
        """What this advertiser's partner sets for everyone under it: the partner's channels (site and app lists,
        with how many line items target or exclude each) and the channels the partner excludes everywhere
        (partner-wide targeting). channel_id: that partner channel's sites and apps."""
        aid = c.allow(account_id)
        pid = await partner_of(aid)
        if channel_id:
            cid = num(channel_id, "channel_id")
            rows, cut = await paged(f"{DV}/v4/partners/{pid}/channels/{cid}/sites", "sites", {"pageSize": 10000})
            return {"account_id": aid, "partner_id": pid, "channel_id": cid, "sites": [s.get("urlOrAppId") for s in rows],
                    "truncated": cut}
        chans, cut = await paged(f"{DV}/v4/partners/{pid}/channels", "channels", {"pageSize": 200})
        tg, _ = await paged(f"{DV}/v4/partners/{pid}/targetingTypes/TARGETING_TYPE_CHANNEL/assignedTargetingOptions",
                            "assignedTargetingOptions", {"pageSize": 200})
        return {"account_id": aid, "partner_id": pid, "truncated": cut,
                "channels": [{"id": str(x.get("channelId") or ""), "name": x.get("displayName"),
                              "line_items_targeting": int(x.get("positivelyTargetedLineItemCount") or 0),
                              "line_items_excluding": int(x.get("negativelyTargetedLineItemCount") or 0)} for x in chans],
                "partner_targeting": [M._option(o) for o in tg]}

    # ------------------------------------------------------------------ YouTube assets
    @c.tool(deadline_arg="deadline")
    async def list_ad_assets(ctx: Context, account_id: str, kind: str | None = None, deadline: float | None = None) -> dict[str, Any]:
        """An advertiser's ad assets (YouTube & Partners and Demand Gen): id, name, type (image or YouTube video), the
        YouTube video id, status and whether it is marked as synthetic (AI-made) content. kind: image or youtube_video."""
        aid = c.allow(account_id)
        want = {"image": "AD_ASSET_TYPE_IMAGE", "youtube_video": "AD_ASSET_TYPE_YOUTUBE_VIDEO"}.get(str(kind or ""), None)
        if kind and not want:
            raise ToolError("kind is image or youtube_video.")
        rows, cut = await paged(f"{DV}/v4/advertisers/{aid}/adAssets", "adAssets", {"pageSize": 5000})
        out = [{"id": str(x.get("adAssetId") or ""), "name": x.get("name"),
                "type": str(x.get("adAssetType") or "").removeprefix("AD_ASSET_TYPE_"),
                "youtube_video_id": (x.get("youtubeVideoAsset") or {}).get("youtubeVideoId"),
                "status": str(x.get("entityStatus") or "").removeprefix("ENTITY_STATUS_"),
                "synthetic": str(x.get("syntheticContentAttestationStatus") or "") or None}
               for x in rows if not want or x.get("adAssetType") == want]
        return {"account_id": aid, "assets": out, "truncated": cut}

    @c.tool()
    async def list_youtube_asset_links(ctx: Context, account_id: str, asset_type: str = "sitelink",
                                       line_item_id: str | None = None, ad_group_id: str | None = None) -> dict[str, Any]:
        """The YouTube assets linked to a YouTube line item or ad group: asset_type sitelink (the sitelink asset
        ids), location or affiliate_location (the location filters set). Give line_item_id or ad_group_id."""
        aid = c.allow(account_id)
        t = YT_ASSETS.get(str(asset_type or ""))
        if not t:
            raise ToolError(f"asset_type is one of {', '.join(YT_ASSETS)}.")
        if bool(line_item_id) == bool(ad_group_id):
            raise ToolError("Give line_item_id or ad_group_id (one of them).")
        base = f"lineItems/{num(line_item_id, 'line_item_id')}" if line_item_id else f"adGroups/{num(ad_group_id, 'ad_group_id')}"
        rows, cut = await paged(f"{DV}/v4/advertisers/{aid}/{base}/youtubeAssetTypes/{t}/youtubeAssetAssociations",
                                "youtubeAssetAssociations", {"pageSize": 10000})
        links = []
        for x in rows:
            ln = x.get("linkedYoutubeAsset") or {}
            links.append({"type": str(x.get("youtubeAssetType") or "").removeprefix("YOUTUBE_ASSET_TYPE_"),
                          "sitelink_asset_id": (ln.get("sitelinkAsset") or {}).get("assetId"),
                          "location_filter": ln.get("locationAssetFilter") or None,
                          "affiliate_location_filter": ln.get("affiliateLocationAssetFilter") or None})
        return {"account_id": aid, "on": base.split("/")[0][:-1], "links": links, "truncated": cut}

    # ------------------------------------------------------------------ custom bidding detail
    @c.tool()
    async def get_custom_bidding_detail(ctx: Context, account_id: str, algorithm_id: str) -> dict[str, Any]:
        """One custom bidding algorithm's scripts or rules versions: which is active, whether DV360 accepted each
        (accepted, rejected, pending), when it was made, and the errors of a rejected one (line, column, message)."""
        aid = c.allow(account_id)
        alg = num(algorithm_id, "algorithm_id")
        scripts, _ = await paged(f"{DV}/v4/customBiddingAlgorithms/{alg}/scripts", "customBiddingScripts",
                                 {"advertiserId": aid, "pageSize": 200})
        try:
            rules, _ = await paged(f"{DV}/v4/customBiddingAlgorithms/{alg}/rules", "customBiddingRules",
                                   {"advertiserId": aid, "pageSize": 200})
        except ApiError as e:
            if e.status not in (400, 404):
                raise
            rules = []                                       # a script-based algorithm has no rules
        return {"account_id": aid, "algorithm_id": alg,
                "scripts": [{"id": str(s.get("customBiddingScriptId") or ""), "active": s.get("active"), "state": s.get("state"),
                             "created": s.get("createTime"),
                             "errors": [{"line": e.get("line"), "column": e.get("column"), "code": e.get("errorCode"),
                                         "message": e.get("errorMessage")} for e in s.get("errors") or []]} for s in scripts],
                "rules": [{"id": str(r.get("customBiddingAlgorithmRulesId") or ""), "active": r.get("active"),
                           "state": r.get("state"), "created": r.get("createTime"), "error": r.get("error") or None}
                          for r in rules]}

    # ------------------------------------------------------------------ the targeting catalogue
    @c.tool(deadline_arg="deadline")
    async def search_targeting_options(ctx: Context, account_id: str, targeting_type: str, query: str | None = None,
                                       limit: int = 50, deadline: float | None = None) -> dict[str, Any]:
        """Look up targeting options by name in DV360's catalogue, to name an id or find one: GEO_REGION (countries,
        regions, cities, postal codes), POI and BUSINESS_CHAIN are searched by DV360; any other type (BROWSER,
        LANGUAGE, EXCHANGE, SENSITIVE_CATEGORY_EXCLUSION, DIGITAL_CONTENT_LABEL_EXCLUSION, VIEWABILITY, DEVICE_TYPE,
        OPERATING_SYSTEM, APP_CATEGORY...) is listed and matched on its name here. Each: id, name, details."""
        aid = c.allow(account_id)
        t = str(targeting_type or "").upper().removeprefix("TARGETING_TYPE_")
        if not re.fullmatch(r"[A-Z_]{2,60}", t):
            raise ToolError("targeting_type is a word such as GEO_REGION or BROWSER.")
        q = str(query or "").strip()
        n = max(1, min(int(limit), 500))
        if t in SEARCHABLE:
            if not q:
                raise ToolError(f"Pass query: the {t.lower().replace('_', ' ')} to search for.")
            terms, field = SEARCHABLE[t]
            got = await c.json("POST", f"{DV}/v4/targetingTypes/TARGETING_TYPE_{t}/targetingOptions:search", headers=auth(),
                               json={"advertiserId": aid, "pageSize": min(n, 200), terms: {field: q}})
            rows = got.get("targetingOptions") or []
        else:
            rows, _ = await paged(f"{DV}/v4/targetingTypes/TARGETING_TYPE_{t}/targetingOptions", "targetingOptions",
                                  {"advertiserId": aid, "pageSize": 200}, cap=CAP)
            if q:
                rows = [o for o in rows if all(w in option_value(o)[0].lower() for w in q.lower().split())]
        out = []
        for o in rows[:n]:
            name, det = option_value(o)
            out.append({"id": str(o.get("targetingOptionId") or ""), "name": name, "details": det})
        return {"account_id": aid, "targeting_type": t, "options": out, "more": len(rows) > n}

    # ------------------------------------------------------------------ people
    @c.tool()
    async def list_users(ctx: Context, account_id: str) -> dict[str, Any]:
        """The people with a role on this advertiser in DV360: name, email, their role here (admin, standard,
        read only, reporting only...) and when they last signed in. Needs user management access in DV360."""
        aid = c.allow(account_id)
        try:
            rows, cut = await paged(f"{DV}/v4/users", "users", {"pageSize": 200, "filter": f'assignedUserRole.advertiserId="{aid}"'})
        except ApiError as e:
            if e.status == 403:
                raise ToolError("This login can't see DV360 users: that needs user management access in DV360.") from None
            raise
        return {"account_id": aid, "truncated": cut,
                "users": [{"name": u.get("displayName"), "email": u.get("email"), "last_login": u.get("lastLoginTime"),
                           "role": next((str(r.get("userRole") or "") for r in u.get("assignedUserRoles") or []
                                         if str(r.get("advertiserId") or "") == aid), None)} for u in rows]}

    # ------------------------------------------------------------------ forecast audiences, lookalikes, invoice currency, Floodlight settings
    @c.tool()
    async def list_forecast_audiences(ctx: Context, account_id: str, kind: str = "user_interests",
                                      search: str | None = None) -> dict[str, Any]:
        """Audiences Google's reach forecast can plan with (beta, allowlisted logins): kind user_interests (Google
        affinity and in-market audiences) or user_lists (your first and third party lists, and whether each can be
        planned). search: names containing it."""
        aid = c.allow(account_id)
        base = f"{DV}/v4/advertisers/{aid}/reachForecast"
        try:
            if kind == "user_interests":
                got, _ = await paged(f"{base}:retrievePlannableUserInterests", "plannableUserInterests", {"pageSize": 5000})
                rows = [{"name": x.get("userInterestDisplayName"), "type": x.get("userInterestType"),
                         "path": x.get("userInterestPath")} for x in got]
            elif kind == "user_lists":
                got, _ = await paged(f"{base}:retrievePlannableUserLists", "plannableUserLists", {"pageSize": 5000})
                rows = [{"name": x.get("displayName"), "type": x.get("userListType"), "plannable": x.get("plannableStatus")}
                        for x in got]
            else:
                raise ToolError("kind is user_interests or user_lists.")
        except ApiError as e:
            if e.status in (403, 404):
                raise ToolError("Google's reach forecast isn't available to this login: the DV360 API offers it in beta, to "
                                "allowlisted users only.") from None
            raise
        q = str(search or "").strip().lower()
        return {"account_id": aid, "kind": kind, "audiences": [r for r in rows if not q or q in str(r.get("name") or "").lower()]}

    @c.tool()
    async def list_lookalike_audiences(ctx: Context, account_id: str) -> dict[str, Any]:
        """Lookalike audiences of this advertiser (DV360 API v5, beta): name, reach level (least, medium, most), the
        countries they cover and the seed lists they were built from."""
        aid = c.allow(account_id)
        try:
            rows, cut = await paged(f"{DV}/v5/lookalikeAudiences", "lookalikeAudiences", {"advertiserId": aid, "pageSize": 200})
        except ApiError as e:
            if e.status in (403, 404):
                raise ToolError("Lookalike audiences are in DV360's API v5 (beta) and aren't available to this login yet.") from None
            raise
        return {"account_id": aid, "truncated": cut,
                "audiences": [{"id": str(x.get("lookalikeAudienceId") or ""), "name": x.get("displayName"),
                               "reach_level": str(x.get("reachLevel") or "").removeprefix("LOOKALIKE_AUDIENCE_REACH_LEVEL_"),
                               "countries": x.get("geographyCodes") or [], "seed_list_ids": x.get("seedAudienceListIds") or []}
                              for x in rows]}

    @c.tool()
    async def get_invoice_currency(ctx: Context, account_id: str, month: str | None = None) -> dict[str, Any]:
        """The currency an advertiser is invoiced in (month YYYYMM; default its current setting)."""
        aid = c.allow(account_id)
        m = str(month or "").strip()
        if m and not re.fullmatch(r"\d{6}", m):
            raise ToolError("month is YYYYMM, e.g. 202611.")
        got = await c.json("GET", f"{DV}/v4/advertisers/{aid}/invoices:lookupInvoiceCurrency", headers=auth(),
                           params={"invoiceMonth": m} if m else {})
        return {"account_id": aid, "month": m or None, "currency": got.get("currencyCode")}

    @c.tool()
    async def get_floodlight_settings(ctx: Context, account_id: str) -> dict[str, Any]:
        """The advertiser's Floodlight group settings (through its Campaign Manager 360 Floodlight configuration):
        conversion lookback windows for clicks and impressions (days), tag type, custom variables and the Active View
        video viewability setting."""
        aid = c.allow(account_id)
        a = await c.json("GET", f"{DV}/v4/advertisers/{aid}", headers=auth())
        gid = str(((a.get("adServerConfig") or {}).get("cmHybridConfig") or {}).get("cmFloodlightConfigId") or "")
        if not gid:
            raise ToolError("This advertiser isn't linked to Campaign Manager 360, so it has no Floodlight group to read.")
        g = await c.json("GET", f"{DV}/v4/floodlightGroups/{gid}", headers=auth(), params={"partnerId": str(a.get("partnerId") or "")})
        lb = g.get("lookbackWindow") or {}
        return {"account_id": aid, "floodlight_group_id": gid, "name": g.get("displayName"),
                "click_lookback_days": lb.get("clickDays"), "impression_lookback_days": lb.get("impressionDays"),
                "web_tag_type": str(g.get("webTagType") or "").removeprefix("WEB_TAG_TYPE_") or None,
                "custom_variables": g.get("customVariables") or None, "active_view": g.get("activeViewConfig") or None}
