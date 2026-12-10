"""
Google Ads MCP Service
======================
A FastMCP HTTP server exposing Google Ads tools.

Transport : streamable-http on GOOGLE_TOOLS_HOST:GOOGLE_TOOLS_PORT (default 127.0.0.1:8812)
Endpoint  : POST /mcp

Authentication
--------------
    X-GOOGLE-ADS-TOKEN -> Google Ads OAuth2 refresh token

Environment Variables
---------------------
    GOOGLE_ADS_DEVELOPER_TOKEN  -> Developer token for the Google Ads API
    GOOGLE_CLIENT_ID            -> OAuth2 client ID (fallback GOOGLE_ADS_APP_ID)
    GOOGLE_CLIENT_SECRET        -> OAuth2 client secret (fallback GOOGLE_ADS_APP_SECRET)
"""

import asyncio
import contextvars
import logging
import os
import re

import uvicorn
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

import functools
import inspect

from platforms import google_ads
import upstream_trace
from constants.constant import VALID_CONVERSION_CATEGORIES, ID_FIELDS_TO_VALIDATE
from constants.constant import TREE_LEVELS, TREE_PAGE_DEFAULT_LIMIT, TREE_PAGE_MAX_LIMIT

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Upstream-call capture: wrap every public async function of the google_ads
# module so the recorded upstream Google Ads API calls (see upstream_trace) are
# attached to the tool response as the top-level `_upstream_calls` key. Because
# the tools call `google_ads.<fn>(...)` by module attribute lookup at call time,
# rebinding the attributes here covers all tools with no per-tool edits.
# ---------------------------------------------------------------------------
# A revoked / expired refresh token surfaces from google-auth as a RefreshError
# whose text carries "invalid_grant" (e.g. "('invalid_grant: Token has been
# expired or revoked.', {...})"); platform code flattens it into the {"error": str}
# envelope. Tag those with recovery="reconnect_token" (same word Meta's healing
# layer uses) so the caller can mark the connection for reconnect.
_RECONNECT_MARKERS = ("invalid_grant", "token has been expired or revoked", "unauthorized_client")


def _tag_recovery(result):
    if isinstance(result, dict) and "recovery" not in result:
        err = result.get("error")
        text = (err if isinstance(err, str) else str(err or "")).lower()
        if text and any(m in text for m in _RECONNECT_MARKERS):
            result["recovery"] = "reconnect_token"
    return result


def _attach_upstream_wrapper(fn):
    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        result = await fn(*args, **kwargs)
        try:
            _tag_recovery(result)
            calls = upstream_trace.collect()
            if calls and isinstance(result, dict) and "_upstream_calls" not in result:
                result["_upstream_calls"] = calls
        except Exception:
            pass
        return result
    return wrapper


def _attach_id_validation_wrapper(fn):
    """Reject a non-numeric id (a name, or a Meta-style 'act_...' id leaked
    from the wrong platform) in any of ID_FIELDS_TO_VALIDATE BEFORE the call
    reaches Google's API. Applied generically to every google_ads.* function
    in the loop below — one place covers every tool that takes any of these
    fields, with no per-tool edits needed."""
    sig = inspect.signature(fn)

    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        try:
            bound = sig.bind_partial(*args, **kwargs).arguments
        except TypeError:
            bound = {}
        for field in ID_FIELDS_TO_VALIDATE:
            if field in bound and (err := _check_numeric_id(field, bound[field])):
                return {"error": err}
        return await fn(*args, **kwargs)
    return wrapper


for _name in dir(google_ads):
    if _name.startswith("_"):
        continue
    _obj = getattr(google_ads, _name, None)
    if inspect.iscoroutinefunction(_obj):
        setattr(google_ads, _name, _attach_upstream_wrapper(_attach_id_validation_wrapper(_obj)))

# ---------------------------------------------------------------------------
# Contextvar: stores request headers for the duration of each HTTP request.
# ---------------------------------------------------------------------------
_request_headers: contextvars.ContextVar[dict] = contextvars.ContextVar(
    "request_headers", default={}
)


def _get_token(header_name: str) -> str:
    return _request_headers.get({}).get(header_name.lower(), "")


def _token() -> str:
    return _get_token("x-google-ads-token")


def _no_token_error():
    return {"error": "Google Ads is not connected. Ask the user to connect it from the Platforms page."}


def _check_customer_id(customer_id: str) -> str | None:
    """Google Ads customer IDs are 10 digits (dashes/spaces optional)."""
    digits = re.sub(r"[-\s]", "", customer_id or "")
    if not digits.isdigit() or len(digits) != 10:
        return (
            f"Invalid customer_id '{customer_id}' — must be a 10-digit Google Ads customer ID "
            "(e.g. 1234567890 or 123-456-7890). Call google_ads_get_accessible_customers to find it."
        )
    return None


def _check_numeric_id(field: str, value) -> str | None:
    """Id filters must be numeric — accepts a single id or a list of ids."""
    if value is None or value == "":
        return None
    vals = value if isinstance(value, (list, tuple)) else [value]
    for v in vals:
        if not str(v).isdigit():
            return (
                f"Invalid {field} '{v}' — must be a numeric ID, not a name. "
                f"Resolve the name to its ID first (e.g. google_ads_get_campaigns), then pass the numeric {field}."
            )
    return None


# ---------------------------------------------------------------------------
# Pure-ASGI middleware
# ---------------------------------------------------------------------------
class HeaderExtractMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            raw = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
            token = _request_headers.set(raw)
            # Fresh upstream-call capture list for this request (see upstream_trace).
            upstream_trace.reset()
            try:
                await self.app(scope, receive, send)
            finally:
                _request_headers.reset(token)
        else:
            await self.app(scope, receive, send)


# ---------------------------------------------------------------------------
# FastMCP app
# ---------------------------------------------------------------------------
mcp = FastMCP(
    "Google Ads MCP",
    stateless_http=True,
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=False,
    ),
)


# ===========================================================================
# ACCOUNT & CUSTOMER TOOLS
# ===========================================================================

@mcp.tool()
async def google_ads_get_accessible_customers() -> dict:
    """
    List all Google Ads accounts accessible by the authenticated user.
    NOTE: This tool does NOT return metrics like spend or cost. If the user asks for account details with spend, you MUST ALSO call google_ads_get_insights (level='account') to fetch the metrics.
    """
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.get_accessible_customers(token)


@mcp.tool()
async def google_ads_get_account(customer_id: str, login_customer_id: str = None) -> dict:
    """Args: customer_id: Google Ads customer ID (digits only)."""
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.get_account(token, customer_id, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_fetch_qc_details(customer_id: str, login_customer_id: str = None) -> dict:
    """Fetch the account's full object tree — campaigns → ad groups → ads — in ONE
    call, with pagination handled for you. Use this for the complete QC tree;
    do NOT loop google_ads_get_campaigns / ad-group / ad tools yourself.

    Only the fields the tree needs are returned (id, name, status). Excludes
    REMOVED objects.

    Args:
        customer_id: Google Ads customer ID (digits only).

    Returns:
        {customer_id, campaigns: [{id, name, status,
            ad_groups: [{id, name, status, ads: [{id, name, status}]}]}],
         counts: {campaigns, ad_groups, ads}}
    """
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.get_qc_details(token, customer_id, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_get_tree_page(
    customer_id: str,
    level: str = "campaign",
    campaign_id: str = None,
    ad_group_id: str = None,
    after: str = None,
    limit: int = TREE_PAGE_DEFAULT_LIMIT,
    name_filter: str = None,
    status_filter: str = "",
    login_customer_id: str = None,
) -> dict:
    """One page of an account's campaign tree, for pickers that load as the user
    scrolls (campaigns) and as a node is opened (its ad groups, then its ads).
    Same rows as google_ads_fetch_qc_details (id, name, status; REMOVED
    excluded) — use that tool when the WHOLE tree is needed.

    Args:
        customer_id:   Google Ads customer ID (digits only). For an MCC, campaigns
                       come from its child accounts; for 'ad_group' / 'ad' pass the
                       campaign's own account_id.
        level:         'campaign' | 'ad_group' | 'ad'
        campaign_id:   For 'ad_group' / 'ad' — that campaign's children
        ad_group_id:   For 'ad' — that ad group's ads
        after:         Cursor from the previous page's next_cursor (campaigns)
        limit:         Campaigns per page, 1–200
        name_filter:   Name contains (case-insensitive), or an id when all digits
        status_filter: Campaigns only — comma-separated ENABLED, PAUSED

    Returns:
        {data: [{id, name, status, account_id, ...}], next_cursor, total_count}
    """
    token = _token()
    if not token:
        return _no_token_error()
    if level not in TREE_LEVELS:
        return {"error": f"level must be one of {list(TREE_LEVELS)}"}
    if not 1 <= int(limit) <= TREE_PAGE_MAX_LIMIT:
        return {"error": f"limit must be between 1 and {TREE_PAGE_MAX_LIMIT}"}
    for name, value in (("campaign_id", campaign_id), ("ad_group_id", ad_group_id)):
        if value and not str(value).isdigit():
            return {"error": f"{name} must be digits"}
    logger.info("google_ads_get_tree_page customer=%s level=%s campaign=%s ad_group=%s after=%s q=%s status=%s",
                customer_id, level, campaign_id, ad_group_id, after, name_filter, status_filter)
    return await google_ads.get_tree_page(
        token, customer_id, level=level, campaign_id=campaign_id, ad_group_id=ad_group_id,
        after=after, limit=int(limit), name_filter=name_filter, status_filter=status_filter,
        login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_list_account_budgets(customer_id: str, login_customer_id: str = None) -> dict:
    """Args: customer_id: Google Ads customer ID (digits only)."""
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.list_account_budgets(token, customer_id, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_list_customer_clients(customer_id: str, login_customer_id: str = None) -> dict:
    """Args: customer_id: Manager account customer ID."""
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.list_customer_clients(token, customer_id, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_get_billing_info(customer_id: str, login_customer_id: str = None) -> dict:
    """Args: customer_id: Google Ads customer ID (digits only)."""
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.get_billing_info(token, customer_id, login_customer_id=login_customer_id)


# ===========================================================================
# CAMPAIGN MANAGEMENT
# ===========================================================================

@mcp.tool()
async def google_ads_get_campaigns(customer_id: str, name_filter: str = None, login_customer_id: str = None) -> dict:
    """List campaigns (excludes REMOVED). To find a campaign by name, pass name_filter
    — it does a server-side substring match (GAQL campaign.name LIKE '%name_filter%'),
    so you DON'T fetch every campaign and match in the model. Use this to resolve a
    campaign name → id before calling google_ads_get_insights.
    DO NOT pass metric conditions (like 'spend > 0') into name_filter. name_filter is STRICTLY for the campaign's title.

    Args:
        customer_id: Google Ads customer ID (digits only).
        name_filter: Optional case-sensitive substring of the campaign name.
    """
    token = _token()
    if not token:
        return _no_token_error()
    if err := _check_customer_id(customer_id):
        return {"error": err}
    customer_id = re.sub(r"[-\s]", "", customer_id)
    return await google_ads.get_campaigns(token, customer_id, name_filter, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_get_campaign(customer_id: str, campaign_id: str, login_customer_id: str = None) -> dict:
    """Args: customer_id, campaign_id: Campaign ID to fetch."""
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.get_campaign(token, customer_id, campaign_id, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_get_campaign_budget(customer_id: str, campaign_id: str, login_customer_id: str = None) -> dict:
    """Args: customer_id, campaign_id."""
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.get_campaign_budget(token, customer_id, campaign_id, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_get_campaign_status(customer_id: str, campaign_id: str, login_customer_id: str = None) -> dict:
    """Args: customer_id, campaign_id."""
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.get_campaign_status(token, customer_id, campaign_id, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_create_campaign(
    customer_id: str,
    name: str,
    budget_amount_micros: int,
    advertising_channel_type: str = "SEARCH",
    status: str = "PAUSED",
    start_date: str = None,
    end_date: str = None,
    contains_eu_political_advertising: str = "DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING",
    bidding_strategy: str = "MANUAL_CPC",
    target_cpa_micros: int = None,
    target_roas: float = None,
    target_spend_micros: int = None,
    target_impression_share_location: str = None,
    location_fraction_micros: int = None,
    cpc_bid_ceiling_micros: int = None,
    advertising_channel_sub_type: str = None,
    merchant_id: str = None,
    feed_label: str = None,
    campaign_priority: int = None,
    app_id: str = None,
    app_store: str = None,
    app_bidding_goal: str = None,
    budget_type: str = "DAILY",
    enable_ai_max: bool = False,
    login_customer_id: str = None,
) -> dict:
    """
    Create a Google Ads campaign. Supports SEARCH, DISPLAY, DISPLAY Dynamic Remarketing,
    VIDEO, DEMAND_GEN, SHOPPING, and App (MULTI_CHANNEL).
    NOTE: For PERFORMANCE_MAX use google_ads_create_performance_max_campaign instead.

    Args:
        customer_id: Google Ads customer ID
        name: Campaign name
        budget_amount_micros: Daily budget in micros (min 10000 = $0.01, 1000000 = $1)
        advertising_channel_type: SEARCH | DISPLAY | VIDEO | DEMAND_GEN | SHOPPING | MULTI_CHANNEL(App)
        status: ENABLED | PAUSED (default PAUSED)
        start_date / end_date: YYYY-MM-DD (optional)
        budget_type: DAILY (average daily budget, default) | TOTAL (campaign total budget).
                     TOTAL sets the CampaignBudget period to CUSTOM_PERIOD and uses
                     total_amount_micros; it requires the campaign to have start_date and
                     end_date. Verified accepted for SEARCH, DEMAND_GEN, SHOPPING; the API
                     rejects it (INVALID_PERIOD) for DISPLAY.
        enable_ai_max: SEARCH ONLY. When True, turns on AI Max for Search — sets
                     ai_max_setting.enable_ai_max plus the Text customization and Final URL
                     expansion asset automations (OPTED_IN). The API rejects it for all
                     other channels (ENUM_VALUE_NOT_PERMITTED / OPERATION_NOT_PERMITTED_FOR_
                     CONTEXT), so it is ignored unless advertising_channel_type is SEARCH.
        bidding_strategy: MANUAL_CPC | ENHANCED_CPC | TARGET_CPA | TARGET_ROAS |
                          MAXIMIZE_CONVERSIONS | MAXIMIZE_CONVERSION_VALUE | MAXIMIZE_CLICKS |
                          TARGET_IMPRESSION_SHARE
                          Can be omitted — auto-inferred from target params:
                            target_cpa_micros set   → TARGET_CPA
                            target_roas set         → TARGET_ROAS
                            target_spend_micros set → MAXIMIZE_CLICKS
                          Not used for App (MULTI_CHANNEL) campaigns.
        target_cpa_micros: Required for TARGET_CPA; optional for MAXIMIZE_CONVERSIONS
        target_roas: Required for TARGET_ROAS; optional for MAXIMIZE_CONVERSION_VALUE (e.g. 3.5 = 350%)
        target_spend_micros: Optional CPC bid ceiling for MAXIMIZE_CLICKS
        target_impression_share_location: SEARCH + TARGET_IMPRESSION_SHARE.
                     ANYWHERE_ON_PAGE | TOP_OF_PAGE | ABSOLUTE_TOP_OF_PAGE
        location_fraction_micros: Target % in micros (1% = 10_000). Required for
                     TARGET_IMPRESSION_SHARE.
        cpc_bid_ceiling_micros: Required CPC ceiling for TARGET_IMPRESSION_SHARE

        --- DISPLAY campaigns ---
        Standard Display: use advertising_channel_type=DISPLAY, no merchant_id needed.
        Bidding: MANUAL_CPC, TARGET_CPA, MAXIMIZE_CONVERSIONS, TARGET_ROAS all supported.

        --- DISPLAY Dynamic Remarketing campaigns ---
        Use advertising_channel_type=DISPLAY with merchant_id (and optionally feed_label) to link
        a Google Merchant Center feed. Google will automatically personalize Responsive Display Ads
        with products each user viewed on your website.
        Full setup flow:
          1. google_ads_create_campaign (DISPLAY + merchant_id) — creates campaign with feed link
          2. google_ads_create_ad_group (ad_group_type=DISPLAY_STANDARD) — creates ad group
          3. google_ads_add_audience_targeting (user_list_id=<remarketing_list_id>) — targets past visitors
          4. google_ads_create_responsive_display_ad — creates the RDA that Google dynamically fills
        Use google_ads_list_audiences to find your remarketing user list ID.

        --- DEMAND_GEN campaigns ---
        bidding_strategy must be one of: TARGET_CPA, TARGET_ROAS, MAXIMIZE_CONVERSIONS, MAXIMIZE_CONVERSION_VALUE, MAXIMIZE_CLICKS
        MANUAL_CPC and ENHANCED_CPC are NOT supported for DEMAND_GEN.

        --- VIDEO campaigns ---
        advertising_channel_sub_type (API v24 Manager goals):
          VIDEO_ACTION (Drive conversions) |
          VIDEO_REACH_TARGET_FREQUENCY (Video reach) |
          VIDEO_SEQUENCE (Ad sequence) |
          YOUTUBE_AUDIO (Audio reach) |
          VIDEO_NON_SKIPPABLE
        Video views: omit advertising_channel_sub_type (no VIDEO_VIEWS enum).
        NOTE: VIDEO channel creation via API may be blocked (MUTATE_NOT_ALLOWED)
        for many accounts — Demand Gen is the supported API path for YouTube ads.

        --- SHOPPING campaigns (merchant_id and feed_label required) ---
        merchant_id: Google Merchant Center account ID
        feed_label: Feed label to target (replaces sales_country in API v24+). Use country code e.g. US, GB, IN
                    or a custom feed label string configured in Merchant Center.
        campaign_priority: 0 (low) | 1 (medium) | 2 (high) — for multi-campaign setups

        --- App campaigns / MULTI_CHANNEL (app_id, app_store, app_bidding_goal all required) ---
        advertising_channel_sub_type: APP_CAMPAIGN | APP_CAMPAIGN_FOR_ENGAGEMENT | APP_CAMPAIGN_FOR_PRE_REGISTRATION
        app_id: App package name (Android) or App Store ID (iOS)
        app_store: GOOGLE_APP_STORE | APPLE_APP_STORE
        app_bidding_goal: OPTIMIZE_INSTALLS_TARGET_INSTALL_COST |
                          OPTIMIZE_IN_APP_CONVERSIONS_TARGET_INSTALL_COST |
                          OPTIMIZE_INSTALLS_WITHOUT_TARGET_INSTALL_COST |
                          OPTIMIZE_IN_APP_CONVERSIONS_TARGET_CONVERSION_COST |
                          OPTIMIZE_RETURN_ON_ADVERTISING_SPEND |
                          OPTIMIZE_PRE_REGISTRATION_CONVERSION_VOLUME
        target_cpa_micros / target_roas: Optional bid targets for App campaigns (auto-set bidding strategy)
    """
    if budget_amount_micros < 10_000:
        return {"error": f"budget_amount_micros must be at least 10000 ($0.01), got {budget_amount_micros}"}
    act = advertising_channel_type.upper()
    _DEMAND_GEN_ALLOWED_STRATEGIES = {"TARGET_CPA", "TARGET_ROAS", "MAXIMIZE_CONVERSIONS", "MAXIMIZE_CONVERSION_VALUE", "MAXIMIZE_CLICKS"}
    if act == "DEMAND_GEN" and bidding_strategy.upper() not in _DEMAND_GEN_ALLOWED_STRATEGIES:
        return {"error": f"DEMAND_GEN campaigns do not support '{bidding_strategy}'. Use one of: TARGET_CPA, TARGET_ROAS, MAXIMIZE_CONVERSIONS, MAXIMIZE_CONVERSION_VALUE, MAXIMIZE_CLICKS"}
    if act == "SHOPPING":
        if not merchant_id:
            return {"error": "merchant_id is required for SHOPPING campaigns"}
        if not feed_label:
            return {"error": "feed_label is required for SHOPPING campaigns (e.g. 'US'). Note: sales_country was removed in API v24."}
    if act == "MULTI_CHANNEL":
        if not app_id:
            return {"error": "app_id is required for App (MULTI_CHANNEL) campaigns"}
        if not app_store:
            return {"error": "app_store is required for App campaigns: GOOGLE_APP_STORE | APPLE_APP_STORE"}
        if not app_bidding_goal:
            return {"error": "app_bidding_goal is required for App campaigns (e.g. OPTIMIZE_INSTALLS_TARGET_INSTALL_COST)"}
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.create_campaign(
        token, customer_id, name, budget_amount_micros,
        advertising_channel_type, status, start_date, end_date,
        contains_eu_political_advertising, bidding_strategy,
        target_cpa_micros, target_roas, target_spend_micros,
        target_impression_share_location, location_fraction_micros,
        cpc_bid_ceiling_micros,
        advertising_channel_sub_type, merchant_id, feed_label, campaign_priority,
        app_id, app_store, app_bidding_goal, budget_type, enable_ai_max,
        login_customer_id=login_customer_id,
    )


@mcp.tool()
async def google_ads_update_campaign(
    customer_id: str,
    campaign_id: str,
    name: str = None,
    status: str = None,
    end_date: str = None,
    login_customer_id: str = None,
) -> dict:
    """
    Args:
        customer_id, campaign_id: Campaign to update
        name: New campaign name (optional)
        status: ENABLED | PAUSED (optional)
        end_date: YYYY-MM-DD (optional)
    """
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.update_campaign(token, customer_id, campaign_id, name, status, end_date, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_pause_campaign(customer_id: str, campaign_id: str, login_customer_id: str = None) -> dict:
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.pause_campaign(token, customer_id, campaign_id, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_enable_campaign(customer_id: str, campaign_id: str, login_customer_id: str = None) -> dict:
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.enable_campaign(token, customer_id, campaign_id, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_remove_campaign(customer_id: str, campaign_id: str, login_customer_id: str = None) -> dict:
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.remove_campaign(token, customer_id, campaign_id, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_create_performance_max_campaign(
    customer_id: str,
    name: str,
    budget_amount_micros: int,
    final_url: str,
    business_name: str,
    headlines: list,
    long_headlines: list,
    descriptions: list,
    marketing_image_resource_names: list,
    square_image_resource_names: list,
    logo_resource_names: list,
    status: str = "PAUSED",
    brand_guidelines_enabled: bool = False,
    contains_eu_political_advertising: str = "DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING",
    video_resource_names: list = None,
    login_customer_id: str = None,
) -> dict:
    """
    Create a Performance Max (PMax) campaign. All assets are required at creation time.
    Upload images/logos first using google_ads_upload_drive_asset, then pass the returned
    resource names here.

    Args:
        customer_id: Google Ads customer ID
        name: Campaign name
        budget_amount_micros: Daily budget in micros (1000000 = $1)
        final_url: Landing page URL (e.g. https://example.com)
        business_name: Business name shown in ads (required, max 25 chars)
        headlines: List of 3–15 SHORT headline strings, max 30 chars each
        long_headlines: List of 1–5 LONG headline strings, max 90 chars each
        descriptions: List of 2–4 description strings, max 90 chars each
        marketing_image_resource_names: List of at least 1 landscape image asset resource name
                                        (1.91:1 ratio, e.g. 1200x628). Upload via google_ads_upload_drive_asset first.
        square_image_resource_names: List of at least 1 square image asset resource name
                                     (1:1 ratio, e.g. 1200x1200). Upload via google_ads_upload_drive_asset first.
        logo_resource_names: List of at least 1 logo asset resource name.
                             Upload via google_ads_upload_drive_asset first.
        status: ENABLED | PAUSED (default: PAUSED)
        brand_guidelines_enabled: Whether Brand Guidelines are enabled for this campaign (default: False).
        contains_eu_political_advertising: DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING (default) |
                                           CONTAINS_EU_POLITICAL_ADVERTISING
        video_resource_names: Optional list of YouTube video asset resource names to include in the asset group.
                              Upload via google_ads_create_video_asset first.
    """
    if not business_name:
        return {"error": "business_name is required for PMax campaigns"}
    if len(business_name) > 25:
        return {"error": f"business_name must be max 25 chars, got {len(business_name)}"}
    if len(headlines) < 3:
        return {"error": f"At least 3 short headlines required, got {len(headlines)}"}
    if len(headlines) > 15:
        return {"error": f"Maximum 15 short headlines allowed, got {len(headlines)}"}
    bad_h = [h for h in headlines if len(h) > 30]
    if bad_h:
        return {"error": f"Short headlines must be max 30 chars each. Too long: {bad_h}"}
    if not long_headlines:
        return {"error": "At least 1 long headline is required (max 90 chars each)"}
    if len(long_headlines) > 5:
        return {"error": f"Maximum 5 long headlines allowed, got {len(long_headlines)}"}
    bad_lh = [h for h in long_headlines if len(h) > 90]
    if bad_lh:
        return {"error": f"Long headlines must be max 90 chars each. Too long: {bad_lh}"}
    if len(descriptions) < 2:
        return {"error": f"At least 2 descriptions required, got {len(descriptions)}"}
    if len(descriptions) > 4:
        return {"error": f"Maximum 4 descriptions allowed, got {len(descriptions)}"}
    bad_d = [d for d in descriptions if len(d) > 90]
    if bad_d:
        return {"error": f"Descriptions must be max 90 chars each. Too long: {bad_d}"}
    if not marketing_image_resource_names:
        return {"error": "At least 1 landscape marketing image resource name is required. Upload via google_ads_upload_drive_asset first."}
    if not square_image_resource_names:
        return {"error": "At least 1 square image resource name is required. Upload via google_ads_upload_drive_asset first."}
    if not logo_resource_names:
        return {"error": "At least 1 logo resource name is required. Upload via google_ads_upload_drive_asset first."}
    if budget_amount_micros < 10_000:
        return {"error": f"budget_amount_micros must be at least 10000 ($0.01), got {budget_amount_micros}"}
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.create_performance_max_campaign(
        token, customer_id, name, budget_amount_micros,
        final_url, business_name, headlines, long_headlines, descriptions,
        marketing_image_resource_names, square_image_resource_names,
        logo_resource_names, status,
        brand_guidelines_enabled, contains_eu_political_advertising,
        video_resource_names,
        login_customer_id=login_customer_id,
    )


@mcp.tool()
async def google_ads_add_pmax_audience_signal(
    customer_id: str,
    asset_group_id: str,
    audience_resource_name: str = None,
    search_theme_text: str = None,
    login_customer_id: str = None,
) -> dict:
    """
    Add an audience or search theme signal to a PMax asset group.
    Signals are soft hints to Google's AI — not hard demographic targeting.

    Args:
        customer_id: Google Ads customer ID
        asset_group_id: Asset group ID — get via GAQL:
            SELECT asset_group.id FROM asset_group WHERE campaign.id = <id>
        audience_resource_name: Audience resource name (customers/{cid}/audiences/{id}).
            Use for remarketing lists, custom segments, or demographic-based audiences.
        search_theme_text: Search theme keyword (max 25 chars). Tells Google what
            searches are relevant to this campaign. Use instead of audience_resource_name
            for keyword-based signals.

    Note: Provide EITHER audience_resource_name OR search_theme_text — not both.
    For demographic hints like female 18+: create an audience with those demographics
    first (in Google Ads UI or via API), then pass its resource name here.
    """
    token = _token()
    if not token:
        return _no_token_error()
    if not audience_resource_name and not search_theme_text:
        return {"error": "Provide either audience_resource_name or search_theme_text"}
    return await google_ads.add_pmax_audience_signal(
        token, customer_id, asset_group_id,
        audience_resource_name, search_theme_text,
        login_customer_id=login_customer_id,
    )


@mcp.tool()
async def google_ads_add_campaign_asset(
    customer_id: str,
    campaign_id: str,
    asset_type: str,
    callout_texts: list = None,
    structured_snippet_header: str = None,
    structured_snippet_values: list = None,
    sitelink_link_text: str = None,
    sitelink_description1: str = None,
    sitelink_description2: str = None,
    sitelink_final_url: str = None,
    login_customer_id: str = None,
) -> dict:
    """
    Add a campaign-level asset (extension) to an existing campaign and link it.
    Works on ANY campaign channel type (Search / Display / Demand Gen / PMax) —
    these attach at the campaign level via CampaignAsset. Assets are permanent
    once created (Google has no API delete for the underlying Asset).

    Args:
        customer_id: Google Ads customer ID (digits only)
        campaign_id: Campaign to attach the asset to (the campaign must exist)
        asset_type: CALLOUT | STRUCTURED_SNIPPET | SITELINK
        callout_texts: CALLOUT — 1+ callout strings, each <=25 chars (one asset each)
        structured_snippet_header: STRUCTURED_SNIPPET — header (e.g. "Brands", "Types")
        structured_snippet_values: STRUCTURED_SNIPPET — 3-10 UNIQUE values, each <=25 chars
        sitelink_link_text: SITELINK — link text, <=25 chars
        sitelink_description1: SITELINK — optional; if set, description2 is also required
        sitelink_description2: SITELINK — optional; if set, description1 is also required
        sitelink_final_url: SITELINK — landing page URL (required for SITELINK)

    Returns:
        {success, resource_names, asset_type}
    """
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.add_campaign_asset(
        token, customer_id, campaign_id, asset_type,
        callout_texts, structured_snippet_header, structured_snippet_values,
        sitelink_link_text, sitelink_description1, sitelink_description2,
        sitelink_final_url, login_customer_id=login_customer_id,
    )


@mcp.tool()
async def google_ads_update_campaign_budget(
    customer_id: str, campaign_budget_id: str, amount_micros: int,
    login_customer_id: str = None,
) -> dict:
    """
    Args:
        customer_id: Google Ads customer ID
        campaign_budget_id: Budget ID to update
        amount_micros: New daily budget in micros (1000000 = $1)
    """
    if amount_micros < 10_000:
        return {"error": f"amount_micros must be at least 10000 ($0.01), got {amount_micros}"}
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.update_campaign_budget(token, customer_id, campaign_budget_id, amount_micros, login_customer_id=login_customer_id)


# ===========================================================================
# AD GROUP TOOLS
# ===========================================================================

@mcp.tool()
async def google_ads_get_ad_groups(customer_id: str, campaign_id: str = None, name_filter: str = None, login_customer_id: str = None) -> dict:
    """List ad groups. Pass name_filter to find an ad group by name (exact match first,
    then substring) — use it to resolve an ad group name → id. campaign_id optional
    (scopes to one campaign)."""
    token = _token()
    if not token:
        return _no_token_error()
    if err := _check_customer_id(customer_id):
        return {"error": err}
    customer_id = re.sub(r"[-\s]", "", customer_id)
    if err := _check_numeric_id("campaign_id", campaign_id):
        return {"error": err}
    return await google_ads.get_ad_groups(token, customer_id, campaign_id, name_filter, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_get_asset_groups(customer_id: str, campaign_id: str = None, login_customer_id: str = None) -> dict:
    """List Performance Max asset groups (the `asset_group` resource — PMax
    campaigns have no ad groups, they use asset groups instead). Identity +
    status only, no metrics. campaign_id optional (scopes to one campaign)."""
    token = _token()
    if not token:
        return _no_token_error()
    if err := _check_customer_id(customer_id):
        return {"error": err}
    customer_id = re.sub(r"[-\s]", "", customer_id)
    if err := _check_numeric_id("campaign_id", campaign_id):
        return {"error": err}
    return await google_ads.get_asset_groups(token, customer_id, campaign_id, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_get_ad_group(customer_id: str, ad_group_id: str, login_customer_id: str = None) -> dict:
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.get_ad_group(token, customer_id, ad_group_id, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_create_ad_group(
    customer_id: str,
    campaign_id: str,
    name: str,
    ad_group_type: str,
    cpc_bid_micros: int = None,
    status: str = "PAUSED",
    channel_strategy: str = None,
    selected_channels: list = None,
    optimized_targeting_enabled: bool = None,
    exclude_demographic_expansion: bool = None,
    target_cpa_micros: int = None,
    target_roas: float = None,
    login_customer_id: str = None,
) -> dict:
    """
    Args:
        customer_id, campaign_id: Target campaign
        name: Ad group name
        ad_group_type: Must match campaign channel:
            SEARCH_STANDARD | SEARCH_DYNAMIC_ADS → Search
            DISPLAY_STANDARD → Display
            UNSPECIFIED → Demand Gen (API has no Demand Gen type; type_ omitted)
            VIDEO_* / SHOPPING_PRODUCT_ADS / APP_CAMPAIGN* as applicable
        cpc_bid_micros: Optional CPC bid in micros. Omit to use campaign bidding default.
        status: ENABLED | PAUSED (default PAUSED)
        channel_strategy: Demand Gen only — ALL_CHANNELS | ALL_OWNED_AND_OPERATED_CHANNELS
        selected_channels: Demand Gen only — list when customizing channels:
            DISPLAY | GMAIL | DISCOVER | YOUTUBE_IN_FEED | YOUTUBE_IN_STREAM | YOUTUBE_SHORTS
            Mutually exclusive with channel_strategy.
        optimized_targeting_enabled: Demand Gen — Manager default True; always send explicitly
        exclude_demographic_expansion: Demand Gen — companion to optimized targeting
        target_cpa_micros / target_roas: Ad-group overrides — only effective when parent
            campaign bidding is TARGET_CPA / TARGET_ROAS (silent no-op otherwise)
    """
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.create_ad_group(
        token, customer_id, campaign_id, name, ad_group_type,
        cpc_bid_micros, status, channel_strategy, selected_channels,
        optimized_targeting_enabled, exclude_demographic_expansion,
        target_cpa_micros, target_roas, login_customer_id=login_customer_id,
    )


@mcp.tool()
async def google_ads_update_ad_group(
    customer_id: str,
    ad_group_id: str,
    name: str = None,
    status: str = None,
    cpc_bid_micros: int = None,
    login_customer_id: str = None,
) -> dict:
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.update_ad_group(token, customer_id, ad_group_id, name, status, cpc_bid_micros, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_pause_ad_group(customer_id: str, ad_group_id: str, login_customer_id: str = None) -> dict:
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.pause_ad_group(token, customer_id, ad_group_id, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_enable_ad_group(customer_id: str, ad_group_id: str, login_customer_id: str = None) -> dict:
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.enable_ad_group(token, customer_id, ad_group_id, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_remove_ad_group(customer_id: str, ad_group_id: str, login_customer_id: str = None) -> dict:
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.remove_ad_group(token, customer_id, ad_group_id, login_customer_id=login_customer_id)


# ===========================================================================
# ADS & CREATIVES
# ===========================================================================

@mcp.tool()
async def google_ads_list_ads(customer_id: str, ad_group_id: str = None, name_filter: str = None, login_customer_id: str = None) -> dict:
    """List ads. ad_group_id filters by ad group (optional). Pass name_filter to find an ad
    by name (exact match first, then substring). Note: many Google ad types have no name."""
    token = _token()
    if not token:
        return _no_token_error()
    if err := _check_customer_id(customer_id):
        return {"error": err}
    customer_id = re.sub(r"[-\s]", "", customer_id)
    if err := _check_numeric_id("ad_group_id", ad_group_id):
        return {"error": err}
    return await google_ads.list_ads(token, customer_id, ad_group_id, name_filter, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_get_ad(customer_id: str, ad_group_id: str, ad_id: str, login_customer_id: str = None) -> dict:
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.get_ad(token, customer_id, ad_group_id, ad_id, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_create_responsive_search_ad(
    customer_id: str,
    ad_group_id: str,
    headlines: list,
    descriptions: list,
    final_url: str,
    login_customer_id: str = None,
) -> dict:
    """
    Args:
        customer_id, ad_group_id: Target ad group
        headlines: List of 3-15 headline strings (max 30 chars each)
        descriptions: List of 2-4 description strings (max 90 chars each)
        final_url: Landing page URL
    """
    token = _token()
    if not token:
        return _no_token_error()
    if not (3 <= len(headlines) <= 15):
        return {"error": f"RSA requires 3-15 headlines, got {len(headlines)}"}
    if not (2 <= len(descriptions) <= 4):
        return {"error": f"RSA requires 2-4 descriptions, got {len(descriptions)}"}
    dup_h = [t for t in headlines if headlines.count(t) > 1]
    if dup_h:
        return {"error": f"Duplicate headlines not allowed: {list(set(dup_h))}"}
    dup_d = [t for t in descriptions if descriptions.count(t) > 1]
    if dup_d:
        return {"error": f"Duplicate descriptions not allowed: {list(set(dup_d))}"}
    return await google_ads.create_responsive_search_ad(token, customer_id, ad_group_id, headlines, descriptions, final_url, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_create_demand_gen_multi_asset_ad(
    customer_id: str,
    ad_group_id: str,
    business_name: str,
    final_url: str,
    headlines: list,
    descriptions: list,
    marketing_image_resource_names: list,
    square_image_resource_names: list,
    logo_image_resource_names: list,
    youtube_video_resource_names: list = None,
    call_to_action: str = None,
    login_customer_id: str = None,
) -> dict:
    """
    Create a Demand Gen Multi-Asset Ad in a Demand Gen campaign ad group.
    Upload images first with google_ads_upload_image_asset.

    Args:
        customer_id: Google Ads customer ID (digits only)
        ad_group_id: Ad group ID — must belong to a DEMAND_GEN campaign
        business_name: Brand name shown in the ad (max 25 chars)
        final_url: Landing page URL
        headlines: 1–5 short headline strings (max 30 chars each)
        descriptions: 1–5 description strings (max 90 chars each)
        marketing_image_resource_names: 1+ landscape image resource names (1.91:1, min 600×314)
        square_image_resource_names: 1+ square image resource names (1:1, min 300×300)
        logo_image_resource_names: 1+ logo resource names (1:1, min 128×128)
        youtube_video_resource_names: Optional YouTube video asset resource names
        call_to_action: Optional CTA button text (sentence case), e.g. "Learn more",
            "Shop now". Omit for Manager's Automated default.

    Returns:
        {success, resource_name}
    """
    token = _token()
    if not token:
        return _no_token_error()
    if not (1 <= len(headlines) <= 5):
        return {"error": f"Requires 1-5 headlines, got {len(headlines)}"}
    if not (1 <= len(descriptions) <= 5):
        return {"error": f"Requires 1-5 descriptions, got {len(descriptions)}"}
    if not marketing_image_resource_names:
        return {"error": "At least one marketing_image_resource_name is required"}
    if not square_image_resource_names:
        return {"error": "At least one square_image_resource_name is required"}
    if not logo_image_resource_names:
        return {"error": "At least one logo_image_resource_name is required"}
    return await google_ads.create_demand_gen_multi_asset_ad(
        token, customer_id, ad_group_id,
        business_name, final_url,
        headlines, descriptions,
        marketing_image_resource_names, square_image_resource_names,
        logo_image_resource_names, youtube_video_resource_names,
        call_to_action,
        login_customer_id=login_customer_id,
    )


@mcp.tool()
async def google_ads_create_demand_gen_carousel_ad(
    customer_id: str,
    ad_group_id: str,
    business_name: str,
    headline: str,
    description: str,
    final_url: str,
    logo_image_resource_name: str,
    carousel_cards: list,
    call_to_action: str = None,
    login_customer_id: str = None,
) -> dict:
    """
    Create a Demand Gen Carousel Ad in a Demand Gen campaign ad group.
    Requires 2–10 carousel cards. Upload images first with google_ads_upload_drive_asset.

    Args:
        customer_id: Google Ads customer ID (digits only)
        ad_group_id: Ad group ID — must belong to a DEMAND_GEN campaign
        business_name: Brand name (max 25 chars)
        headline: Top-level ad headline (max 30 chars) — shown above the carousel
        description: Single description string (max 90 chars)
        final_url: Default landing page URL for the ad (applies to all cards)
        logo_image_resource_name: Logo image resource name (1:1, min 128×128)
        carousel_cards: List of card objects, each with:
            headline (str, max 30 chars)
            marketing_image_rn (str, landscape 1.91:1 resource name)
            square_image_rn (str, square 1:1 resource name)
            final_url (str, optional — per-card URL override)
            call_to_action (str, optional — PER-CARD CTA; enum key or sentence-case.
                Omit for Automated. Valid: Apply now, Book now, Contact us, Donate now,
                Download, Get quote, Learn more, See more, Shop now, Sign up, Subscribe,
                Visit site.)
        call_to_action: Optional ad-level DEFAULT CTA applied only to cards that don't
            set their own. Carousel CTA is per-card in Manager (no ad-wide control);
            omit everywhere for Manager's Automated default.

    Returns:
        {success, resource_name}
    """
    token = _token()
    if not token:
        return _no_token_error()
    if not final_url:
        return {"error": "final_url is required"}
    if not (2 <= len(carousel_cards) <= 10):
        return {"error": f"Carousel ad requires 2-10 cards, got {len(carousel_cards)}"}
    for i, card in enumerate(carousel_cards):
        for field in ("headline", "marketing_image_rn", "square_image_rn"):
            if not card.get(field):
                return {"error": f"Card {i} missing required field: {field}"}
    return await google_ads.create_demand_gen_carousel_ad(
        token, customer_id, ad_group_id,
        business_name, headline, description, final_url, logo_image_resource_name, carousel_cards,
        call_to_action,
        login_customer_id=login_customer_id,
    )


@mcp.tool()
async def google_ads_create_demand_gen_video_responsive_ad(
    customer_id: str,
    ad_group_id: str,
    business_name: str,
    final_url: str,
    headlines: list,
    long_headlines: list,
    descriptions: list,
    youtube_video_resource_names: list,
    logo_image_resource_names: list,
    breadcrumb1: str = None,
    breadcrumb2: str = None,
    ad_name: str = None,
    call_to_action: str = None,
    login_customer_id: str = None,
) -> dict:
    """
    Create a Demand Gen Video Responsive Ad in a Demand Gen campaign ad group.
    Upload YouTube videos as assets first with google_ads_create_video_asset.

    Args:
        customer_id: Google Ads customer ID (digits only)
        ad_group_id: Ad group ID — must belong to a DEMAND_GEN campaign
        business_name: Brand name (max 25 chars)
        final_url: Landing page URL
        headlines: 1–5 short headline strings (max 30 chars each)
        long_headlines: 1–5 long headline strings (max 90 chars each)
        descriptions: 1–5 description strings (max 90 chars each)
        youtube_video_resource_names: 1–5 YouTube video asset resource names
        logo_image_resource_names: 1+ logo resource names (1:1, min 128×128)
        breadcrumb1: Optional first URL path component shown after the domain (NO dots, e.g. "Shop" not "shop.com")
        breadcrumb2: Optional second URL path component (NO dots allowed)
        ad_name: Internal name for this ad in Google Ads. Auto-generated from business_name if omitted.
        call_to_action: Optional CTA button. Video ads use a CallToActionAsset (enum), not a
            plain string — pass sentence-case text ("Learn more", "Play now") or the enum key
            (LEARN_MORE, PLAY_NOW). Omit for Manager's Automated default. Valid: Apply now,
            Book now, Buy now, Contact us, Donate now, Download, Get quote, Learn more, Order now,
            Play now, See more, Shop now, Sign up, Start now, Subscribe, Visit site, Watch now.

    Returns:
        {success, resource_name}
    """
    token = _token()
    if not token:
        return _no_token_error()
    if not (1 <= len(headlines) <= 5):
        return {"error": f"Requires 1-5 headlines, got {len(headlines)}"}
    if not (1 <= len(long_headlines) <= 5):
        return {"error": f"Requires 1-5 long_headlines, got {len(long_headlines)}"}
    if not (1 <= len(descriptions) <= 5):
        return {"error": f"Requires 1-5 descriptions, got {len(descriptions)}"}
    if not youtube_video_resource_names:
        return {"error": "At least one youtube_video_resource_name is required"}
    if not logo_image_resource_names:
        return {"error": "At least one logo_image_resource_name is required"}
    if breadcrumb1 and "." in breadcrumb1:
        return {"error": f"breadcrumb1 must not contain dots (got '{breadcrumb1}'). Use a path component like 'Shop' or 'Products', not a domain name."}
    if breadcrumb2 and "." in breadcrumb2:
        return {"error": f"breadcrumb2 must not contain dots (got '{breadcrumb2}'). Use a path component like 'Sale' or 'NewArrivals', not a domain name."}
    return await google_ads.create_demand_gen_video_responsive_ad(
        token, customer_id, ad_group_id,
        business_name, final_url,
        headlines, long_headlines, descriptions,
        youtube_video_resource_names, logo_image_resource_names,
        breadcrumb1, breadcrumb2, ad_name, call_to_action,
        login_customer_id=login_customer_id,
    )


@mcp.tool()
async def google_ads_create_responsive_display_ad(
    customer_id: str,
    ad_group_id: str,
    headlines: list,
    long_headline: str,
    descriptions: list,
    business_name: str,
    final_url: str,
    marketing_image_resource_names: list,
    logo_image_resource_names: list = None,
    square_image_resource_names: list = None,
    square_logo_image_resource_names: list = None,
    login_customer_id: str = None,
) -> dict:
    """
    Create a Responsive Display Ad in a Display campaign ad group.
    Upload images first with google_ads_upload_drive_asset.

    Args:
        customer_id: Google Ads customer ID (digits only)
        ad_group_id: Ad group ID — must belong to a DISPLAY campaign with DISPLAY_STANDARD ad group
        headlines: 1–5 short headline strings (max 30 chars each)
        long_headline: Single long headline (max 90 chars)
        descriptions: 1–5 description strings (max 90 chars each)
        business_name: Brand/business name shown in the ad (max 25 chars)
        final_url: Landing page URL
        marketing_image_resource_names: 1+ landscape image resource names (1.91:1 ratio, min 600×314)
        logo_image_resource_names: Optional landscape logo images (4:1 ratio, min 512×128)
        square_image_resource_names: Optional square marketing images (1:1, min 300×300)
        square_logo_image_resource_names: Optional square logo images (1:1, min 128×128).
            At least one of logo_image_resource_names or square_logo_image_resource_names is required.

    Returns:
        {success, resource_name}
    """
    token = _token()
    if not token:
        return _no_token_error()
    if not (1 <= len(headlines) <= 5):
        return {"error": f"Responsive display ad requires 1-5 headlines, got {len(headlines)}"}
    if not long_headline or not long_headline.strip():
        return {"error": "long_headline is required"}
    if not (1 <= len(descriptions) <= 5):
        return {"error": f"Responsive display ad requires 1-5 descriptions, got {len(descriptions)}"}
    if not marketing_image_resource_names:
        return {"error": "At least one marketing_image_resource_name is required"}
    if not logo_image_resource_names and not square_logo_image_resource_names:
        return {"error": "At least one of logo_image_resource_names or square_logo_image_resource_names is required"}
    return await google_ads.create_responsive_display_ad(
        token, customer_id, ad_group_id,
        headlines, long_headline, descriptions,
        business_name, final_url,
        marketing_image_resource_names, logo_image_resource_names,
        square_image_resource_names, square_logo_image_resource_names,
        login_customer_id=login_customer_id,
    )


@mcp.tool()
async def google_ads_update_ad(
    customer_id: str,
    ad_group_id: str,
    ad_id: str,
    ad_type: str = "rsa",
    headlines: list = None,
    descriptions: list = None,
    final_url: str = None,
    phone_number: str = None,
    marketing_image_resource_names: list = None,
    logo_image_resource_names: list = None,
    login_customer_id: str = None,
) -> dict:
    
    """
    Update an existing ad. Supported ad types and their updatable fields:
      - rsa (Responsive Search Ad): headlines (3-15, max 30 chars), descriptions (2-4, max 90 chars), final_url
      - call_ad: headlines (max 2), descriptions (max 2), phone_number, final_url
      - responsive_display: headlines (max 5), descriptions (max 5), marketing_image_resource_names, logo_image_resource_names, final_url
    Args:
        customer_id: Google Ads customer ID
        ad_group_id: Ad group containing the ad
        ad_id: ID of the ad to update
        ad_type: One of rsa | call_ad | responsive_display (default: rsa)
        headlines: Replaces all existing headlines
        descriptions: Replaces all existing descriptions
        final_url: New landing page URL
        phone_number: (call_ad only) New phone number
        marketing_image_resource_names: (responsive_display only) Image asset resource names
        logo_image_resource_names: (responsive_display only) Logo asset resource names
    """
    token = _token()
    if not token:
        return _no_token_error()
    if not any([headlines, descriptions, final_url, phone_number,
                marketing_image_resource_names, logo_image_resource_names]):
        return {"error": "Provide at least one field to update"}
    t = ad_type.lower()
    if t == "rsa":
        if headlines is not None and not (3 <= len(headlines) <= 15):
            return {"error": f"RSA requires 3-15 headlines, got {len(headlines)}"}
        if descriptions is not None and not (2 <= len(descriptions) <= 4):
            return {"error": f"RSA requires 2-4 descriptions, got {len(descriptions)}"}
        if headlines is not None and len(headlines) != len(set(headlines)):
            dups = list({h for h in headlines if headlines.count(h) > 1})
            return {"error": f"Duplicate headlines not allowed: {dups}"}
        if descriptions is not None and len(descriptions) != len(set(descriptions)):
            dups = list({d for d in descriptions if descriptions.count(d) > 1})
            return {"error": f"Duplicate descriptions not allowed: {dups}"}
    elif t == "call_ad":
        if headlines is not None and len(headlines) > 2:
            return {"error": f"Call ad supports max 2 headlines, got {len(headlines)}"}
        if descriptions is not None and len(descriptions) > 2:
            return {"error": f"Call ad supports max 2 descriptions, got {len(descriptions)}"}
    elif t == "responsive_display":
        if headlines is not None and len(headlines) > 5:
            return {"error": f"Responsive display ad supports max 5 headlines, got {len(headlines)}"}
        if descriptions is not None and len(descriptions) > 5:
            return {"error": f"Responsive display ad supports max 5 descriptions, got {len(descriptions)}"}
    return await google_ads.update_ad(
        token, customer_id, ad_group_id, ad_id,
        ad_type, headlines, descriptions, final_url,
        phone_number, marketing_image_resource_names, logo_image_resource_names,
        login_customer_id=login_customer_id,
    )


@mcp.tool()
async def google_ads_pause_ad(customer_id: str, ad_group_id: str, ad_id: str, login_customer_id: str = None) -> dict:
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.pause_ad(token, customer_id, ad_group_id, ad_id, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_enable_ad(customer_id: str, ad_group_id: str, ad_id: str, login_customer_id: str = None) -> dict:
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.enable_ad(token, customer_id, ad_group_id, ad_id, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_remove_ad(customer_id: str, ad_group_id: str, ad_id: str, login_customer_id: str = None) -> dict:
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.remove_ad(token, customer_id, ad_group_id, ad_id, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_list_assets(customer_id: str, asset_type: str = None, login_customer_id: str = None) -> dict:
    """Args: customer_id, asset_type: Filter by type e.g. IMAGE, TEXT, YOUTUBE_VIDEO (optional)."""
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.list_assets(token, customer_id, asset_type, login_customer_id=login_customer_id)


# ===========================================================================
# KEYWORDS & TARGETING
# ===========================================================================

@mcp.tool()
async def google_ads_list_keywords(customer_id: str, ad_group_id: str = None, login_customer_id: str = None) -> dict:
    """Args: customer_id, ad_group_id: Filter by ad group (optional)."""
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.list_keywords(token, customer_id, ad_group_id, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_add_keyword(
    customer_id: str,
    ad_group_id: str,
    keywords: list,
    match_type: str = "BROAD",
    cpc_bid_micros: int = None,
    status: str = "ENABLED",
    login_customer_id: str = None,
) -> dict:
    """
    Add one or more keywords to an ad group in a single API call.

    Args:
        customer_id, ad_group_id: Target ad group
        keywords: List of keywords to add. Each item can be:
                  - A plain string: "running shoes"  (uses match_type/status defaults)
                  - A dict for per-keyword overrides:
                    {"text": "running shoes", "match_type": "EXACT", "cpc_bid_micros": 500000, "status": "PAUSED"}
                  All fields in the dict are optional except "text".
        match_type: Default match type for keywords that don't specify one — BROAD | PHRASE | EXACT
        cpc_bid_micros: Default CPC bid override in micros (optional)
        status: Default status for keywords that don't specify one — ENABLED | PAUSED

    Returns:
        {success, added: <count>, resource_names: [...]}
    """
    if not keywords:
        return {"error": "keywords list cannot be empty"}
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.add_keyword(token, customer_id, ad_group_id, keywords, match_type, cpc_bid_micros, status, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_pause_keyword(customer_id: str, ad_group_id: str, criterion_id: str, login_customer_id: str = None) -> dict:
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.pause_keyword(token, customer_id, ad_group_id, criterion_id, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_enable_keyword(customer_id: str, ad_group_id: str, criterion_id: str, login_customer_id: str = None) -> dict:
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.enable_keyword(token, customer_id, ad_group_id, criterion_id, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_remove_keyword(customer_id: str, ad_group_id: str, criterion_id: str, login_customer_id: str = None) -> dict:
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.remove_keyword(token, customer_id, ad_group_id, criterion_id, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_set_keyword_bid(
    customer_id: str, ad_group_id: str, criterion_id: str, cpc_bid_micros: int,
    login_customer_id: str = None,
) -> dict:
    """Args: cpc_bid_micros: Bid in micros (1000000 = $1)."""
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.set_keyword_bid(token, customer_id, ad_group_id, criterion_id, cpc_bid_micros, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_set_ad_group_bid(
    customer_id: str, ad_group_id: str, cpc_bid_micros: int,
    login_customer_id: str = None,
) -> dict:
    """Args: cpc_bid_micros: Bid in micros (1000000 = $1)."""
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.set_ad_group_bid(token, customer_id, ad_group_id, cpc_bid_micros, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_list_negative_keywords(
    customer_id: str, campaign_id: str = None, ad_group_id: str = None,
    login_customer_id: str = None,
) -> dict:
    """Args: customer_id, campaign_id or ad_group_id (optional filters)."""
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.list_negative_keywords(token, customer_id, campaign_id, ad_group_id, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_add_negative_keyword(
    customer_id: str,
    keyword_text: str,
    match_type: str = "BROAD",
    campaign_id: str = None,
    ad_group_id: str = None,
    login_customer_id: str = None,
) -> dict:
    """Args: match_type: BROAD | PHRASE | EXACT."""
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.add_negative_keyword(token, customer_id, keyword_text, match_type, campaign_id, ad_group_id, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_list_location_targets(customer_id: str, campaign_id: str, login_customer_id: str = None) -> dict:
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.list_location_targets(token, customer_id, campaign_id, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_add_location_targeting(
    customer_id: str,
    campaign_id: str,
    geo_target_constant_id: str,
    negative: bool = False,
    login_customer_id: str = None,
) -> dict:
    """
    Add location targeting to a Google Ads campaign via CampaignCriterionService.

    IMPORTANT: NOT supported for Demand Gen or YouTube campaigns — these use a different
    targeting model. Will return a clear error if attempted on those campaign types.
    Supported for: Search, Display, Shopping, Video (non-Demand Gen).

    Args:
        geo_target_constant_id: Location as a NAME or numeric geo target constant ID.
            Names are resolved automatically (e.g. 'India', 'California', 'New York'),
            or pass a numeric id directly (e.g. '2840' for USA, '1007785' for Mumbai).
        negative: True to exclude this location
    """
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.add_location_targeting(token, customer_id, campaign_id, geo_target_constant_id, negative, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_resolve_geo_targets(customer_id: str, names: list) -> dict:
    """
    Resolve a batch of location NAMES to their canonical Google geo targets, for
    display/confirmation before creating a campaign (not a mutation).

    Args:
        names: location names as the user typed them (e.g. ['pune', 'delhi']).

    Returns {"results": [{input, id, name, canonical_name}, ...]} — one entry per
    input, in order. Unmatched inputs come back with id=None (keep the raw name).
    canonical_name is Google's comma-joined form, e.g. 'Pune,Maharashtra,India'.
    """
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.resolve_geo_targets(token, customer_id, names)


@mcp.tool()
async def google_ads_resolve_languages(customer_id: str, names: list, login_customer_id: str = None) -> dict:
    """
    Resolve a batch of language NAMES to language constants, for display and
    pre-create validation (not a mutation).

    Args:
        names: language names as the user typed them (e.g. ['english', 'hindi']).

    Returns {"results": [{input, id, name, suggestion}, ...]} — one per input.
    id=None means unresolved; `suggestion` is the closest valid language name
    ("did you mean …?") so the caller can re-ask before creating the campaign.
    """
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.resolve_languages(token, customer_id, names, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_list_audiences(customer_id: str, login_customer_id: str = None) -> dict:
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.list_audiences(token, customer_id, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_add_audience_targeting(
    customer_id: str, ad_group_id: str, user_list_id: str,
    login_customer_id: str = None,
) -> dict:
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.add_audience_targeting(token, customer_id, ad_group_id, user_list_id, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_list_language_constants(customer_id: str, login_customer_id: str = None) -> dict:
    """
    List all targetable language constants from Google Ads.
    Use this to find the exact language name or numeric ID before calling
    google_ads_add_language_targeting. Returns id, name, and code for each language.
    """
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.list_language_constants(token, customer_id, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_add_language_targeting(
    customer_id: str,
    campaign_id: str,
    language_ids: list,
    login_customer_id: str = None,
) -> dict:
    """
    Add language targeting to a Google Ads campaign via CampaignCriterionService.

    IMPORTANT: NOT supported for Demand Gen or YouTube campaigns — these use a different
    targeting model. Will return a clear error if attempted on those campaign types.
    Supported for: Search, Display, Shopping, Video (non-Demand Gen).

    Args:
        customer_id: Google Ads customer ID (digits only)
        campaign_id: Campaign ID to apply language targeting to
        language_ids: List of language names (e.g. ["English", "Hindi"]) or
                      numeric language constant IDs (e.g. ["1000", "1023"]).
                      Names are matched case-insensitively against Google's language_constant table.

    Returns:
        {success, resource_names}
    """
    token = _token()
    if not token:
        return _no_token_error()
    if not language_ids:
        return {"error": "At least one language_id is required"}
    return await google_ads.add_language_targeting(token, customer_id, campaign_id, language_ids, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_add_gender_targeting(
    customer_id: str,
    ad_group_id: str,
    genders: list,
    negative: bool = False,
    bid_modifier: float = None,
    login_customer_id: str = None,
) -> dict:
    """
    Add gender targeting to a Google Ads ad group.

    Args:
        customer_id: Google Ads customer ID (digits only)
        ad_group_id: Ad group ID to apply targeting to
        genders: List of gender values: MALE | FEMALE | UNDETERMINED
            UNDETERMINED_GENDER is also accepted and normalized to UNDETERMINED automatically.
            To target ONLY females: set genders=["MALE","UNDETERMINED"], negative=True
            (this excludes males and undetermined, leaving only female).
            To boost female bids: set genders=["FEMALE"], bid_modifier=1.3 (30% bid increase).
        negative: True to EXCLUDE the listed genders (default False)
        bid_modifier: Optional bid adjustment multiplier (e.g. 1.3 = +30%, 0.5 = -50%).
                      Cannot be used with negative=True.

    Returns:
        {success, resource_names}
    """
    token = _token()
    if not token:
        return _no_token_error()
    valid = {"MALE", "FEMALE", "UNDETERMINED", "UNDETERMINED_GENDER"}
    for g in genders:
        if g.upper() not in valid:
            return {"error": f"Invalid gender '{g}'. Use: MALE, FEMALE, UNDETERMINED (UNDETERMINED_GENDER also accepted)"}
    if negative and bid_modifier is not None:
        return {"error": "Cannot use bid_modifier with negative=True. Use one or the other."}
    return await google_ads.add_gender_targeting(token, customer_id, ad_group_id, genders, negative, bid_modifier, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_add_age_range_targeting(
    customer_id: str,
    ad_group_id: str,
    age_ranges: list,
    negative: bool = False,
    bid_modifier: float = None,
    login_customer_id: str = None,
) -> dict:
    """
    Add age range targeting to a Google Ads ad group.

    Args:
        customer_id: Google Ads customer ID (digits only)
        ad_group_id: Ad group ID to apply targeting to
        age_ranges: List of age range values:
            AGE_RANGE_18_24 | AGE_RANGE_25_34 | AGE_RANGE_35_44 |
            AGE_RANGE_45_54 | AGE_RANGE_55_64 | AGE_RANGE_65_UP | AGE_RANGE_UNDETERMINED
            To target 18+: use negative=False with all desired ranges (e.g. ["AGE_RANGE_18_24","AGE_RANGE_25_34",...])
            To exclude under-18: set age_ranges=["AGE_RANGE_UNDETERMINED"], negative=True
        negative: True to EXCLUDE the listed age ranges (default False)
        bid_modifier: Optional bid adjustment (e.g. 1.2 = +20% for a particular age range).
                      Cannot be used with negative=True.

    Returns:
        {success, resource_names}
    """
    token = _token()
    if not token:
        return _no_token_error()
    valid = {"AGE_RANGE_18_24", "AGE_RANGE_25_34", "AGE_RANGE_35_44",
             "AGE_RANGE_45_54", "AGE_RANGE_55_64", "AGE_RANGE_65_UP", "AGE_RANGE_UNDETERMINED"}
    for ar in age_ranges:
        if ar.upper() not in valid:
            return {"error": f"Invalid age_range '{ar}'. Use: AGE_RANGE_18_24, AGE_RANGE_25_34, AGE_RANGE_35_44, AGE_RANGE_45_54, AGE_RANGE_55_64, AGE_RANGE_65_UP, AGE_RANGE_UNDETERMINED"}
    if negative and bid_modifier is not None:
        return {"error": "Cannot use bid_modifier with negative=True."}
    return await google_ads.add_age_range_targeting(token, customer_id, ad_group_id, age_ranges, negative, bid_modifier, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_add_parental_status_targeting(
    customer_id: str,
    ad_group_id: str,
    parental_statuses: list,
    negative: bool = False,
    bid_modifier: float = None,
    login_customer_id: str = None,
) -> dict:
    """Add parental-status targeting to a Display ad group.

    parental_statuses: PARENT | NOT_A_PARENT | UNDETERMINED
    Not supported on Demand Gen (use Customer Audience attach instead).
    """
    token = _token()
    if not token:
        return _no_token_error()
    valid = {"PARENT", "NOT_A_PARENT", "UNDETERMINED"}
    for ps in parental_statuses:
        if str(ps).upper() not in valid:
            return {"error": f"Invalid parental_status '{ps}'. Use: {sorted(valid)}"}
    if negative and bid_modifier is not None:
        return {"error": "Cannot use bid_modifier with negative=True."}
    return await google_ads.add_parental_status_targeting(
        token, customer_id, ad_group_id, parental_statuses, negative,
        bid_modifier, login_customer_id=login_customer_id,
    )


@mcp.tool()
async def google_ads_add_household_income_targeting(
    customer_id: str,
    ad_group_id: str,
    income_ranges: list,
    negative: bool = False,
    bid_modifier: float = None,
    login_customer_id: str = None,
) -> dict:
    """Add household-income targeting to a Display ad group.

    income_ranges: INCOME_RANGE_0_50 | INCOME_RANGE_50_60 | INCOME_RANGE_60_70 |
                   INCOME_RANGE_70_80 | INCOME_RANGE_80_90 | INCOME_RANGE_90_UP |
                   INCOME_RANGE_UNDETERMINED
    Only serves in select countries (Google restriction).
    """
    token = _token()
    if not token:
        return _no_token_error()
    valid = {
        "INCOME_RANGE_0_50", "INCOME_RANGE_50_60", "INCOME_RANGE_60_70",
        "INCOME_RANGE_70_80", "INCOME_RANGE_80_90", "INCOME_RANGE_90_UP",
        "INCOME_RANGE_UNDETERMINED",
    }
    for ir in income_ranges:
        if str(ir).upper() not in valid:
            return {"error": f"Invalid income_range '{ir}'. Use: {sorted(valid)}"}
    if negative and bid_modifier is not None:
        return {"error": "Cannot use bid_modifier with negative=True."}
    return await google_ads.add_household_income_targeting(
        token, customer_id, ad_group_id, income_ranges, negative,
        bid_modifier, login_customer_id=login_customer_id,
    )


@mcp.tool()
async def google_ads_link_asset_to_campaign(
    customer_id: str,
    campaign_id: str,
    asset_resource_name: str,
    field_type: str,
    login_customer_id: str = None,
) -> dict:
    """
    Attach an asset (image, video, logo) to a campaign via CampaignAsset.
    Use this to attach Drive-uploaded images or YouTube video assets to Display/Demand Gen campaigns.

    Args:
        customer_id: Google Ads customer ID (digits only)
        campaign_id: Campaign to attach the asset to
        asset_resource_name: Asset resource name (e.g. from google_ads_upload_drive_asset or google_ads_create_video_asset)
        field_type: How the asset is used. Common values:
            YOUTUBE_VIDEO       — attach a YouTube video asset to a Display/Video campaign
            MARKETING_IMAGE     — landscape image (1.91:1)
            SQUARE_MARKETING_IMAGE — square image (1:1)
            LOGO                — landscape logo (4:1)
            LANDSCAPE_LOGO      — landscape logo (4:1)
            PORTRAIT_MARKETING_IMAGE — portrait image (4:5)
            CALL_TO_ACTION_SELECTION — call-to-action text asset
            HEADLINE            — headline text asset
            DESCRIPTION         — description text asset

    Returns:
        {success, resource_name}
    """
    token = _token()
    if not token:
        return _no_token_error()
    if not asset_resource_name:
        return {"error": "asset_resource_name is required"}
    if not field_type:
        return {"error": "field_type is required (e.g. YOUTUBE_VIDEO, MARKETING_IMAGE, LOGO)"}
    return await google_ads.link_asset_to_campaign(token, customer_id, campaign_id, asset_resource_name, field_type, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_set_campaign_conversion_goal(
    customer_id: str,
    campaign_id: str,
    goal_category: str,
    biddable: bool = True,
    goal_origin: str = "WEBSITE",
    login_customer_id: str = None,
) -> dict:
    """
    Set which conversion category a campaign should optimize for (bid toward).
    Use this to wire a specific conversion type (e.g. Sign-Ups) as the campaign's
    optimization target. The conversion action for that category must already exist
    (create it first with google_ads_create_conversion_action if needed).

    Args:
        customer_id: Google Ads customer ID (digits only)
        campaign_id: Campaign to configure conversion goals for
        goal_category: Conversion category to set as biddable/non-biddable. Values:
            PURCHASE | SIGNUP | LEAD | PAGE_VIEW | DOWNLOAD | ADD_TO_CART |
            BEGIN_CHECKOUT | SUBSCRIBE | PHONE_CALL_LEAD | IMPORTED_LEAD |
            SUBMIT_LEAD_FORM | BOOK_APPOINTMENT | REQUEST_QUOTE | GET_DIRECTIONS |
            OUTBOUND_CLICK | CONTACT | ENGAGEMENT | STORE_VISIT | STORE_SALE | DEFAULT
        biddable: True (default) = campaign optimizes for this conversion category.
                  False = exclude this category from optimization.
        goal_origin: Where conversions occur. Default WEBSITE. Options:
            WEBSITE | APP | CALL_FROM_ADS | STORE | YOUTUBE | GOOGLE_HOSTED

    Returns:
        {success, resource_name, biddable}

    Example — optimize a Display campaign only for Sign-Ups:
        goal_category="SIGNUP", biddable=True, goal_origin="WEBSITE"
    """
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.set_campaign_conversion_goal(
        token, customer_id, campaign_id, goal_category, biddable, goal_origin,
        login_customer_id=login_customer_id,
    )


# ===========================================================================
# REPORTING & ANALYTICS
# ===========================================================================

@mcp.tool()
async def google_ads_get_insights(
    customer_id: str,
    level: str = "campaign",
    # None = NO date filter → the entity's natural all-time / active-period
    # totals (time-scope policy 2026-07-23). Only pass a value when the user
    # (or the conversation's established window) actually specified one.
    date_range: str = None,
    breakdown: str = None,
    # one id, or a list of ids (the docstring and _check_numeric_id always allowed a
    # list; typed `str`, the tool schema refused one)
    campaign_id: str | list[str] = None,
    ad_group_id: str | list[str] = None,
    ad_id: str = None,
    keyword_id: str = None,
    aggregate: bool = False,
    login_customer_id: str = None,
) -> dict:
    """
    Account-scoped performance for entities at a level — the Google Ads equivalent
    of meta_get_insights. With no id filters it returns ALL entities at `level` for
    the account; pass an id to drill into one specific campaign/ad group/ad/keyword.

    aggregate=True combines the selected entities into ONE row (sums metrics,
    recomputes ctr/avg_cpc/avg_cpm/roas) — e.g. level="ad_group", ad_group_id=["X","Y"],
    aggregate=True → a single combined total for those two ad groups (across any
    campaigns). With a breakdown, it combines per segment instead.

    Args:
        customer_id: 10-digit Google Ads customer ID (e.g. 1234567890).
        level:       account | campaign | ad_group | ad | keyword
        date_range:  A Google preset — TODAY | YESTERDAY | LAST_7_DAYS | LAST_14_DAYS | LAST_30_DAYS |
                     THIS_MONTH | LAST_MONTH | THIS_WEEK_MON_TODAY | LAST_WEEK_MON_SUN (there is NO
                     LAST_90_DAYS / LAST_60_DAYS etc.) — OR an explicit "YYYY-MM-DD to YYYY-MM-DD"
                     range for any other window (e.g. 90 days → "2026-04-11 to 2026-07-09").
        breakdown:   Optional. Segment: device | date | day_of_week | hour | network.
                     Demographic/geo: gender | age | location
                     (these come from dedicated views — account/campaign/ad_group levels only).
        campaign_id: Optional numeric filter — scope to one campaign (any level).
        ad_group_id: Optional numeric filter — scope to one ad group (ad_group/ad/keyword levels).
        ad_id:       Optional numeric filter — scope to one ad (ad level).
        keyword_id:  Optional numeric filter — scope to one keyword/criterion (keyword level).

    For IMPRESSION SHARE (is my winner budget-capped? is rank/quality the issue?) use
    google_ads_get_impression_share. For per-keyword QUALITY SCORE use
    google_ads_get_quality_score — those metrics are not available in this tool.

    Returns:
        {performance: [{<ids/names>, <breakdown?>, impressions, clicks, cost, conversions,
                        conversions_value, ctr_pct, avg_cpc, avg_cpm, cost_per_conversion,
                        conversion_rate_pct, roas}], level, breakdown, date_range}
    """
    token = _token()
    if not token:
        return _no_token_error()
    if err := _check_customer_id(customer_id):
        return {"error": err}
    customer_id = re.sub(r"[-\s]", "", customer_id)
    for fname, fval in (("campaign_id", campaign_id), ("ad_group_id", ad_group_id),
                        ("ad_id", ad_id), ("keyword_id", keyword_id)):
        if err := _check_numeric_id(fname, fval):
            return {"error": err}
    return await google_ads.get_insights(
        token, customer_id, level, date_range, breakdown, campaign_id, ad_group_id, ad_id, keyword_id,
        aggregate=aggregate, login_customer_id=login_customer_id,
    )


@mcp.tool()
async def google_ads_get_impression_share(
    customer_id: str,
    level: str = "campaign",
    date_range: str = "LAST_30_DAYS",
    campaign_id: str = None,
) -> dict:
    """
    Search impression share and WHERE it is being lost — the evidence needed to
    answer 'is this winner capped by budget?' and 'why did CPC rise — auction
    pressure or budget?'. Not available in google_ads_get_insights.

    Read the result like this:
      - search_impression_share_pct: how much of eligible impressions you won.
      - lost_is_budget_pct: share lost because BUDGET ran out → a budget-capped
        winner (raise budget). This is the key budget_reallocation_engine signal.
      - lost_is_rank_pct: share lost to AD RANK (bid/Quality Score) → improve bid
        or quality, not budget.
      - top / absolute_top_impression_share_pct: how often you showed at the top.

    Args:
        customer_id: 10-digit Google Ads customer ID.
        level:       campaign | ad_group (Google exposes IS at these levels only).
        date_range:  Preset or "YYYY-MM-DD to YYYY-MM-DD" (see google_ads_get_insights).
        campaign_id: Optional — scope ad_group results to one campaign.

    Search/Shopping campaigns only; Display/Video rows return 0. A 0% value can mean
    'below Google's reporting threshold', not literally zero.
    """
    token = _token()
    if not token:
        return _no_token_error()
    if err := _check_customer_id(customer_id):
        return {"error": err}
    customer_id = re.sub(r"[-\s]", "", customer_id)
    if err := _check_numeric_id("campaign_id", campaign_id):
        return {"error": err}
    return await google_ads.get_impression_share(token, customer_id, level, date_range, campaign_id)


@mcp.tool()
async def google_ads_get_quality_score(
    customer_id: str,
    date_range: str = "LAST_30_DAYS",
    ad_group_id: str = None,
) -> dict:
    """
    Per-keyword Quality Score (1-10) and its three components — the evidence for
    'why is my CPC high / this keyword under-serving?'. Not in google_ads_get_insights.

    Components are BELOW_AVERAGE / AVERAGE / ABOVE_AVERAGE:
      - expected_ctr: is the keyword expected to be clicked?
      - ad_relevance: does the ad match the keyword intent?
      - landing_page_experience: is the landing page relevant/fast?
    A low component points to the specific fix (creative vs landing page vs keyword).

    Args:
        customer_id: 10-digit Google Ads customer ID.
        date_range:  Preset or "YYYY-MM-DD to YYYY-MM-DD".
        ad_group_id: Optional — scope to one ad group.

    Keyword (Search) level only. quality_score is null when there isn't enough data.
    """
    token = _token()
    if not token:
        return _no_token_error()
    if err := _check_customer_id(customer_id):
        return {"error": err}
    customer_id = re.sub(r"[-\s]", "", customer_id)
    if err := _check_numeric_id("ad_group_id", ad_group_id):
        return {"error": err}
    return await google_ads.get_quality_score(token, customer_id, date_range, ad_group_id)


# ---------------------------------------------------------------------------
# LAYER 1 — server-side aggregation (use these instead of pulling all campaigns
# and ranking in the model). See docs/PORTFOLIO_SCALE_DESIGN.md.
# ---------------------------------------------------------------------------

@mcp.tool()
async def google_ads_get_top_campaigns(
    customer_id: str,
    metric: str = "cost",
    n: int = 10,
    min_spend: float = 0.0,
    date_range: str = "LAST_30_DAYS",
) -> dict:
    """Top-N campaigns for an account, ranked and capped SERVER-SIDE — use this
    instead of google_ads_get_insights + sorting in your head. Correct for "which
    campaigns should I scale / which are wasting money / top spenders".

    Args:
        customer_id: 10-digit Google Ads customer ID.
        metric:      cost | conversions | conversions_value | clicks | impressions | roas
                     (roas = conversions_value / cost, ranked after a bounded pull).
        n:           how many to return (1-100, default 10).
        min_spend:   exclude campaigns spending below this (account currency) — filter
                     out noise and tiny-spend ROAS outliers. Default 0.
        date_range:  preset or "YYYY-MM-DD to YYYY-MM-DD" (see google_ads_get_insights).

    Returns: {top_campaigns: [{campaign_id, campaign_name, cost, conversions,
             conversions_value, roas, ...}], metric, n, min_spend, date_range}
    """
    token = _token()
    if not token:
        return _no_token_error()
    if err := _check_customer_id(customer_id):
        return {"error": err}
    customer_id = re.sub(r"[-\s]", "", customer_id)
    return await google_ads.get_top_campaigns(token, customer_id, date_range, metric, n, min_spend)


@mcp.tool()
async def google_ads_get_account_rollup(
    customer_id: str,
    top_n: int = 5,
    min_spend: float = 0.0,
    date_range: str = "LAST_30_DAYS",
) -> dict:
    """One-account portfolio SUMMARY computed server-side — totals, blended ROAS,
    campaign count, and top/bottom-N by spend and ROAS. Use this per account when
    auditing many accounts, then aggregate across accounts, instead of pulling every
    campaign. Returns ~3*top_n rows + totals, never the full campaign list.

    Args:
        customer_id: 10-digit Google Ads customer ID.
        top_n:       size of each top/bottom list (1-50, default 5).
        min_spend:   floor for ROAS ranking so tiny-spend outliers don't top the list.
        date_range:  preset or "YYYY-MM-DD to YYYY-MM-DD".

    Returns: {customer_id, date_range, campaign_count, totals{cost,conversions,
             conversions_value,clicks,impressions}, blended_roas, top_by_spend[],
             top_by_roas[], bottom_by_roas[]}
    """
    token = _token()
    if not token:
        return _no_token_error()
    if err := _check_customer_id(customer_id):
        return {"error": err}
    customer_id = re.sub(r"[-\s]", "", customer_id)
    return await google_ads.get_account_rollup(token, customer_id, date_range, top_n, min_spend)


@mcp.tool()
async def google_ads_get_change_history(
    customer_id: str,
    date_range: str = "LAST_14_DAYS",
    limit: int = 200,
) -> dict:
    """What CHANGED in this Google Ads account — budget/bid/status/targeting/creative
    edits with timestamps + who made them (change_event). Use to attribute a performance
    shift to a specific change ('what changed around when CPA spiked?'). Evidence, not
    inference — pair with insights when diagnosing a sudden move.

    Args:
        customer_id: 10-digit Google Ads customer ID.
        date_range:  LAST_7_DAYS | LAST_14_DAYS | LAST_30_DAYS | TODAY | YESTERDAY
                     (Google limits change history to the last 30 days).
        limit:       max events (1-10000, the API maximum; default 200).

    Returns: {changes: [{change_date_time, resource_type, operation, changed_fields[],
             user_email, client_type}], date_range, count, truncated}
             — truncated=true means `limit` was reached; raise it for older events.
    """
    token = _token()
    if not token:
        return _no_token_error()
    if err := _check_customer_id(customer_id):
        return {"error": err}
    customer_id = re.sub(r"[-\s]", "", customer_id)
    return await google_ads.get_change_history(token, customer_id, date_range, limit)


# Bulk insights — a specific LIST of ids in one batched query. For ALL entities
# at a level use google_ads_get_insights(level=…). All share the unified builder.

@mcp.tool()
async def google_ads_bulk_get_account_insights(
    customer_ids: list[str],
    date_range: str = "LAST_30_DAYS",
    login_customer_id: str = None,
) -> dict:
    """Insights for a specific LIST of account ids (customer_ids).
    This fetches account-level totals for multiple accounts.
    """
    token = _token()
    if not token:
        return _no_token_error()
    if not customer_ids:
        return {"error": "customer_ids is required"}
    
    import asyncio
    results = {}
    
    async def _fetch(cid):
        import re
        cid_clean = re.sub(r"[-\s]", "", str(cid))
        try:
            res = await google_ads.get_insights(
                token, cid_clean, "account", date_range, login_customer_id=login_customer_id
            )
            return cid_clean, res
        except Exception as e:
            return cid_clean, {"error": str(e)}
            
    tasks = [_fetch(cid) for cid in customer_ids]
    for task in asyncio.as_completed(tasks):
        cid_clean, res = await task
        results[cid_clean] = res
        
    return results

@mcp.tool()
async def google_ads_bulk_get_campaign_insights(
    customer_id: str,
    campaign_ids: list[str],
    date_range: str = "LAST_30_DAYS",
    breakdown: str = None,
    aggregate: bool = False,
    login_customer_id: str = None,
) -> dict:
    """Insights for a specific LIST of campaign ids (one query). For ALL campaigns
    use google_ads_get_insights(level='campaign'). breakdown: device|date|day_of_week|hour|network.
    aggregate=True combines them into ONE row (sums metrics, recomputes ratios)."""
    token = _token()
    if not token:
        return _no_token_error()
    if err := _check_customer_id(customer_id):
        return {"error": err}
    customer_id = re.sub(r"[-\s]", "", customer_id)
    if err := _check_numeric_id("campaign_ids", campaign_ids):
        return {"error": err}
    return await google_ads.get_insights(
        token, customer_id, "campaign", date_range, breakdown, campaign_id=campaign_ids,
        aggregate=aggregate,
        login_customer_id=login_customer_id,
    )


@mcp.tool()
async def google_ads_bulk_get_ad_group_insights(
    customer_id: str,
    ad_group_ids: list[str],
    date_range: str = "LAST_30_DAYS",
    breakdown: str = None,
    aggregate: bool = False,
    login_customer_id: str = None,
) -> dict:
    """Insights for a specific LIST of ad group ids. For ALL ad groups use
    google_ads_get_insights(level='ad_group').
    aggregate=True combines them into ONE row (sums metrics, recomputes ratios)."""
    token = _token()
    if not token:
        return _no_token_error()
    if err := _check_customer_id(customer_id):
        return {"error": err}
    customer_id = re.sub(r"[-\s]", "", customer_id)
    if err := _check_numeric_id("ad_group_ids", ad_group_ids):
        return {"error": err}
    return await google_ads.get_insights(
        token, customer_id, "ad_group", date_range, breakdown, ad_group_id=ad_group_ids,
        aggregate=aggregate,
        login_customer_id=login_customer_id,
    )


@mcp.tool()
async def google_ads_bulk_get_ad_insights(
    customer_id: str,
    ad_ids: list[str],
    date_range: str = "LAST_30_DAYS",
    breakdown: str = None,
    aggregate: bool = False,
    login_customer_id: str = None,
) -> dict:
    """Insights for a specific LIST of ad ids. For ALL ads use
    google_ads_get_insights(level='ad').
    aggregate=True combines them into ONE row (sums metrics, recomputes ratios)."""
    token = _token()
    if not token:
        return _no_token_error()
    if err := _check_customer_id(customer_id):
        return {"error": err}
    customer_id = re.sub(r"[-\s]", "", customer_id)
    if err := _check_numeric_id("ad_ids", ad_ids):
        return {"error": err}
    return await google_ads.get_insights(
        token, customer_id, "ad", date_range, breakdown, ad_id=ad_ids,
        aggregate=aggregate,
        login_customer_id=login_customer_id,
    )


@mcp.tool()
async def google_ads_bulk_get_keyword_insights(
    customer_id: str,
    keyword_ids: list[str],
    date_range: str = "LAST_30_DAYS",
    breakdown: str = None,
    login_customer_id: str = None,
) -> dict:
    """Insights for a specific LIST of keyword (criterion) ids. For ALL keywords use
    google_ads_get_insights(level='keyword')."""
    token = _token()
    if not token:
        return _no_token_error()
    if err := _check_customer_id(customer_id):
        return {"error": err}
    customer_id = re.sub(r"[-\s]", "", customer_id)
    if err := _check_numeric_id("keyword_ids", keyword_ids):
        return {"error": err}
    return await google_ads.get_insights(
        token, customer_id, "keyword", date_range, breakdown, keyword_id=keyword_ids,
        login_customer_id=login_customer_id,
    )


@mcp.tool()
async def google_ads_get_performance_comparison(
    customer_id: str,
    period1: str = "THIS_MONTH",
    period2: str = None,
    level: str = "campaign",
    campaign_id: str = None,
    ad_group_id: str = None,
    campaign_ids: list = None,
    ad_group_ids: list = None,
    ad_ids: list = None,
    aggregate: bool = False,
    breakdown: str = None,
    login_customer_id: str = None,
    extra_metrics: list = None,
) -> dict:
    """
    Period-over-period comparison with per-entity deltas (delta_pct + direction) —
    the Google Ads equivalent of meta_get_insights_comparison. Fetches both periods
    and computes the deltas for you, so you don't call a performance tool twice.

    OMIT period2 in almost all cases — the tool auto-derives the correct EQUAL-LENGTH,
    ADJACENT baseline (LAST_7_DAYS → the prior 7 days; THIS_MONTH → LAST_MONTH). Only
    pass period2 when the user explicitly names a specific baseline. NEVER pass a short
    window vs a longer one (e.g. LAST_7_DAYS vs LAST_14_DAYS) — it's overridden anyway.

    Args:
        customer_id: Google Ads customer ID
        period1: current period — a preset (LAST_7_DAYS | LAST_14_DAYS | LAST_30_DAYS | LAST_90_DAYS | THIS_MONTH | LAST_MONTH | TODAY | YESTERDAY) or 'YYYY-MM-DD to YYYY-MM-DD'
        period2: OPTIONAL baseline — omit to auto-derive the prior equal-length window; or a preset / 'YYYY-MM-DD to YYYY-MM-DD'
        level: entity — campaign | ad_group | asset_group (Performance Max) | ad | keyword;
               breakdown — device | date | day_of_week | hour | network | gender | age | location
        breakdown: OPTIONAL — same segment set as `level`'s breakdown values; if set it
               OVERRIDES level (so a "by network" comparison can be requested the same way
               as google_ads_get_insights: breakdown="network" + campaign_id=<id>).
        campaign_id: optional filter (ad_group level + any breakdown level)
        ad_group_id: optional filter (ad / keyword levels)
        extra_metrics: OPTIONAL extra GAQL metrics for campaign / ad_group comparisons,
               [{name, field: "metrics.<name>", transform: raw|pct|micros|round2}].
               Read by a separate query; on failure data.extra_metrics_error is set
               and the core comparison is unaffected.

    Returns:
        {success, data: {period1, period2, level,
          entities: [{name, metrics: {<metric>: {period1, period2, delta_pct, direction}}}]}}
    """
    token = _token()
    if not token:
        return _no_token_error()
    # THE SAME GUARD EVERY OTHER GOOGLE TOOL ALREADY HAS, and the one place it
    # was missing. Without it a non-Google id — a Meta "act_…" leaking in from
    # a platform switch — reached `get_performance_comparison` → `_build_client`
    # → `_detect_and_cache` → `_discover_hierarchy` →
    # CustomerService.ListAccessibleCustomers. One wasted discovery RPC per
    # distinct bad id, against a Basic Access daily operation quota.
    #
    # Rejecting HERE, before the client is built, is what makes that impossible
    # rather than merely unlikely: nothing downstream can reach the API.
    if err := _check_customer_id(customer_id):
        return {"error": err}
    customer_id = re.sub(r"[-\s]", "", customer_id)
    # THE PLURAL IDS TOO. These reach `_ga_id_clause`, which builds
    # IN ({", ".join(vals)}) with no escaping, so an unvalidated value
    # ends up in the query text as-is. The other tools already validate
    # their list parameters and `_check_numeric_id` accepts lists, so
    # this is the same guard applied to every id the tool forwards.
    for fname, fval in (("campaign_id", campaign_id), ("ad_group_id", ad_group_id),
                        ("campaign_ids", campaign_ids), ("ad_group_ids", ad_group_ids),
                        ("ad_ids", ad_ids)):
        if err := _check_numeric_id(fname, fval):
            return {"error": err}
    return await google_ads.get_performance_comparison(
        token, customer_id, period1, period2, level, campaign_id, ad_group_id,
        campaign_ids=campaign_ids, ad_group_ids=ad_group_ids, ad_ids=ad_ids,
        aggregate=aggregate, breakdown=breakdown,
        login_customer_id=login_customer_id, extra_metrics=extra_metrics,
    )


# device / date / location breakdowns removed — use
# google_ads_get_insights(breakdown="device"|"date"|"location"|"gender"|"age"|…).

@mcp.tool()
async def google_ads_get_search_terms_report(
    customer_id: str,
    date_range: str = "LAST_30_DAYS",
    campaign_id: str = None,
    login_customer_id: str = None,
) -> dict:
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.get_search_terms_report(token, customer_id, date_range, campaign_id, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_run_gaql_query(customer_id: str, query: str, login_customer_id: str = None) -> dict:
    """Escape hatch: run an arbitrary GAQL query for any metric the typed tools
    don't surface. Prefer the dedicated tools first (google_ads_get_insights,
    google_ads_get_impression_share, google_ads_get_quality_score); use this only
    for metrics/segments none of them expose.

    Args:
        customer_id: 10-digit Google Ads customer ID.
        query:       A valid GAQL query string.

    GAQL essentials:
      - Shape: SELECT <fields> FROM <resource> WHERE <conditions> ORDER BY <field> LIMIT <n>
      - No JOINs; one resource per query. Metrics are metrics.*, segments are segments.*.
      - cost is metrics.cost_micros (÷ 1,000,000 for currency); most rates are 0..1.
      - Date: `segments.date DURING LAST_30_DAYS` (preset) or
        `segments.date BETWEEN '2026-04-01' AND '2026-06-30'` (custom; no LAST_90_DAYS preset).

    Metric cookbook (fields the typed tools may not return):
      - Impression share (also via google_ads_get_impression_share):
          SELECT campaign.name, metrics.search_impression_share,
                 metrics.search_budget_lost_impression_share,
                 metrics.search_rank_lost_impression_share,
                 metrics.search_top_impression_share,
                 metrics.search_absolute_top_impression_share
          FROM campaign WHERE segments.date DURING LAST_30_DAYS
      - Quality Score (per keyword): metrics via ad_group_criterion.quality_info.quality_score,
          .creative_quality_score, .search_predicted_ctr, .post_click_quality_score
          FROM keyword_view
      - All vs biddable conversions: metrics.all_conversions, metrics.all_conversions_value
      - View-through conversions: metrics.view_through_conversions
      - Video: metrics.video_views, metrics.video_view_rate, metrics.video_quartile_p100_rate
      - Cross-network segment: segments.ad_network_type (SEARCH | CONTENT | YOUTUBE_* | MIXED)
      - Conversion action detail: segments.conversion_action_name, segments.conversion_action_category
    """
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.run_gaql_query(token, customer_id, query, login_customer_id=login_customer_id)


# ===========================================================================
# RECOMMENDATIONS
# ===========================================================================

@mcp.tool()
async def google_ads_list_recommendations(
    customer_id: str, recommendation_type: str = None,
    login_customer_id: str = None,
) -> dict:
    """Args: recommendation_type: Optional filter e.g. KEYWORD, BID, BUDGET (optional)."""
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.list_recommendations(token, customer_id, recommendation_type, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_apply_recommendation(
    customer_id: str, recommendation_resource_name: str,
    login_customer_id: str = None,
) -> dict:
    """Args: recommendation_resource_name: Full resource name from list_recommendations."""
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.apply_recommendation(token, customer_id, recommendation_resource_name, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_dismiss_recommendation(
    customer_id: str, recommendation_resource_name: str,
    login_customer_id: str = None,
) -> dict:
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.dismiss_recommendation(token, customer_id, recommendation_resource_name, login_customer_id=login_customer_id)


# ===========================================================================
# KEYWORD IDEAS / DISCOVERY
# ===========================================================================

@mcp.tool()
async def google_ads_get_keyword_ideas(
    customer_id: str,
    keywords: list = None,
    language_id: str = "1000",
    location_ids: list = None,
    page_url: str = None,
    login_customer_id: str = None,
) -> dict:
    """
    Generate keyword ideas (Google Keyword Planner) from a landing-page URL,
    seed keywords, or both — like the "Get keyword suggestions" panel in Google
    Ads Manager. Provide at least one of keywords or page_url.

    Args:
        customer_id: Google Ads customer ID
        keywords: Optional list of seed keyword/product/service strings
        language_id: Language constant ID (1000=English)
        location_ids: List of geo target constant IDs (optional)
        page_url: Optional landing page URL to scan for keyword ideas
    """
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.get_keyword_ideas(token, customer_id, keywords, language_id, location_ids, page_url, login_customer_id=login_customer_id)


# ===========================================================================
# CONVERSION TRACKING
# ===========================================================================

@mcp.tool()
async def google_ads_list_conversions(customer_id: str, login_customer_id: str = None) -> dict:
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.list_conversions(token, customer_id, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_create_conversion_action(
    customer_id: str,
    name: str,
    category: str = "DEFAULT",
    type_: str = "WEBPAGE",
    default_value: float = 0.0,
    counting_type: str = "ONE_PER_CLICK",
    login_customer_id: str = None,
) -> dict:
    """
    Args:
        name: Conversion action name
        category: Valid values — DEFAULT | PAGE_VIEW | PURCHASE | SIGNUP | DOWNLOAD |
                  ADD_TO_CART | BEGIN_CHECKOUT | SUBSCRIBE_PAID | PHONE_CALL_LEAD |
                  IMPORTED_LEAD | SUBMIT_LEAD_FORM | BOOK_APPOINTMENT | REQUEST_QUOTE |
                  GET_DIRECTIONS | OUTBOUND_CLICK | CONTACT | ENGAGEMENT | STORE_VISIT |
                  STORE_SALE | QUALIFIED_LEAD | CONVERTED_LEAD.
                  NOTE: "LEAD" is NOT a valid value — use SUBMIT_LEAD_FORM, IMPORTED_LEAD,
                  PHONE_CALL_LEAD, QUALIFIED_LEAD, or CONVERTED_LEAD instead.
        type_: WEBPAGE | PHONE_CALL | APP_INSTALL | etc.
        default_value: Default conversion value
        counting_type: ONE_PER_CLICK | MANY_PER_CLICK
    """
    if category not in VALID_CONVERSION_CATEGORIES:
        suggestion = ""
        if category.upper() == "LEAD":
            suggestion = " Did you mean SUBMIT_LEAD_FORM, IMPORTED_LEAD, PHONE_CALL_LEAD, QUALIFIED_LEAD, or CONVERTED_LEAD?"
        return {"error": f"Invalid category '{category}'.{suggestion} Valid values: {sorted(VALID_CONVERSION_CATEGORIES)}"}
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.create_conversion_action(token, customer_id, name, category, type_, default_value, counting_type, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_get_conversion_performance(
    customer_id: str,
    date_range: str = "LAST_30_DAYS",
    login_customer_id: str = None,
) -> dict:
    token = _token()
    if not token:
        return _no_token_error()
    return await google_ads.get_conversion_performance(token, customer_id, date_range, login_customer_id=login_customer_id)


# ===========================================================================
# IMAGE → GOOGLE ADS ASSET UPLOAD
# ===========================================================================

@mcp.tool()
async def google_ads_upload_image_asset(
    customer_id: str,
    image_base64: str,
    filename: str = "upload.jpg",
    mime_type: str = None,
    login_customer_id: str = None,
) -> dict:
    """
    Upload a browser/local image as a Google Ads image asset.
    Returns resource_name for Display RDA / Demand Gen / PMax creatives
    (logo_resource_names, marketing_image_resource_names, etc.).

    Supported image formats: JPEG, PNG, GIF, WebP, TIFF, BMP.
    Videos are not supported — use YouTube + google_ads_create_video_asset.

    Args:
        customer_id: Google Ads customer ID (10 digits)
        image_base64: Raw image bytes, base64-encoded (no data: URL prefix required)
        filename: Original filename (used as the asset name)
        mime_type: Optional MIME type; inferred from filename when omitted
        login_customer_id: Optional MCC login customer id
    """
    import base64

    token = _token()
    if not token:
        return _no_token_error()
    if not image_base64 or not str(image_base64).strip():
        return {"error": "image_base64 is required"}
    raw_b64 = str(image_base64).strip()
    if "," in raw_b64 and raw_b64.lower().startswith("data:"):
        raw_b64 = raw_b64.split(",", 1)[1]
    try:
        file_bytes = base64.b64decode(raw_b64, validate=False)
    except Exception as exc:
        return {"error": f"Invalid base64 image data: {exc}"}
    name = (filename or "upload.jpg").rsplit("/", 1)[-1] or "upload.jpg"
    mime = (mime_type or "").split(";")[0].strip().lower()
    if not mime:
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        mime = {
            "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
            "gif": "image/gif", "webp": "image/webp", "tif": "image/tiff",
            "tiff": "image/tiff", "bmp": "image/bmp",
        }.get(ext, "image/jpeg")
    return await google_ads.upload_image_asset(
        token, customer_id, file_bytes, name, mime,
        login_customer_id=login_customer_id,
    )


@mcp.tool()
async def google_ads_upload_drive_asset(
    customer_id: str,
    file_ids: list[str],
    login_customer_id: str = None,
) -> dict:
    """
    Download one or more images from Google Drive and upload them as Google Ads image assets.
    Uploads are processed in parallel. The returned resource_names can be used in Performance Max
    campaigns (marketing_image_urls / square_image_urls) and other ad creatives.

    Supported image formats: JPEG, PNG, GIF, WebP, TIFF, BMP.
    Note: Videos are not supported for direct upload — upload to YouTube first and use the video ID.

    Args:
        customer_id: Google Ads customer ID
        file_ids: List of Google Drive file IDs (NOT filenames or URLs).
                  If the user provides filenames, call drive_search_files first to get the file_ids.
                  For a single file pass a list with one item.
    """
    if not file_ids:
        return {"error": "file_ids cannot be empty"}
    token = _token()
    if not token:
        return _no_token_error()
    drive_token = _get_token("x-google-drive-token")
    if not drive_token:
        return {"error": "Google Drive is not connected. Ask the user to connect it from the Platforms page."}
    results = await asyncio.gather(
        *[google_ads.upload_drive_asset(token, drive_token, customer_id, fid, login_customer_id=login_customer_id) for fid in file_ids],
        return_exceptions=True,
    )
    return {
        fid: ({"error": str(r)} if isinstance(r, Exception) else r)
        for fid, r in zip(file_ids, results)
    }


@mcp.tool()
async def google_ads_create_video_asset(
    customer_id: str,
    youtube_url_or_id: str,
    name: str,
    login_customer_id: str = None,
) -> dict:
    """
    Create a Google Ads video asset from a YouTube video.
    Google Ads does not support direct video byte upload — the video must already be on YouTube.
    The returned resource_name can be used in Performance Max campaigns and other video ad formats.

    Args:
        customer_id: Google Ads customer ID
        youtube_url_or_id: YouTube video URL (e.g. https://www.youtube.com/watch?v=abc123)
                           or just the video ID (e.g. abc123).
                           Also accepts youtu.be and YouTube Shorts URLs.
        name: A descriptive name for this asset (used for identification in Google Ads)
    """
    token = _token()
    if not token:
        return _no_token_error()
    if not youtube_url_or_id or not youtube_url_or_id.strip():
        return {"error": "youtube_url_or_id is required"}
    if not name or not name.strip():
        return {"error": "name is required"}
    return await google_ads.create_video_asset(token, customer_id, youtube_url_or_id, name, login_customer_id=login_customer_id)


# ---------------------------------------------------------------------------
# Experiments (A/B Testing)
# ---------------------------------------------------------------------------

_VALID_EXPERIMENT_TYPES = frozenset({
    "SEARCH_CUSTOM",
    "DISPLAY_CUSTOM",
    "YOUTUBE_CUSTOM",
})


@mcp.tool()
async def google_ads_create_experiment(
    customer_id: str,
    name: str,
    base_campaign_id: str,
    start_date: str,
    end_date: str,
    traffic_split_percent: int = 50,
    suffix: str = "_experiment",
    experiment_type: str = "SEARCH_CUSTOM",
    description: str | None = None,
    login_customer_id: str = None,
) -> dict:
    """
    Create a Google Ads Campaign Experiment (A/B test) based on an existing campaign.

    Google Ads automatically creates a copy of the base campaign (the "treatment" arm)
    with the given suffix appended to its name. You then modify the treatment campaign
    in Google Ads UI or via API before the start_date. Traffic is split between
    the original (control) and the copy (treatment) at the specified percentage.

    Args:
        customer_id: Google Ads customer ID (digits only, no dashes)
        name: Descriptive name for the experiment (e.g. "Broad vs Exact Match Test")
        base_campaign_id: ID of the existing campaign to use as the control arm
        start_date: Experiment start date in YYYY-MM-DD format
        end_date: Experiment end date in YYYY-MM-DD format
        traffic_split_percent: Percentage of traffic sent to the treatment arm (1–99, default 50)
        suffix: String appended to the treatment campaign's name (default "_experiment").
                Use something descriptive like "_video_test" or "_broad_match"
        experiment_type: SEARCH_CUSTOM (default) | DISPLAY_CUSTOM | YOUTUBE_CUSTOM —
                         must match the base campaign's channel type
        description: Optional description of what is being tested

    Returns:
        {experiment_id, resource_name, name, traffic_split_percent, start_date, end_date,
         suffix, status, note}
        The note explains that the treatment campaign was auto-created and should be
        modified before start_date.
    """
    token = _token()
    if not token:
        return _no_token_error()

    customer_id = customer_id.replace("-", "").strip()
    if not customer_id.isdigit():
        return {"error": "customer_id must be numeric digits only"}
    if not base_campaign_id.strip().isdigit():
        return {"error": "base_campaign_id must be a numeric campaign ID"}
    if not name or not name.strip():
        return {"error": "name is required"}
    if not start_date or not end_date:
        return {"error": "start_date and end_date are required (YYYY-MM-DD)"}
    if not (1 <= traffic_split_percent <= 99):
        return {"error": "traffic_split_percent must be between 1 and 99"}
    exp_type = experiment_type.upper()
    if exp_type not in _VALID_EXPERIMENT_TYPES:
        return {
            "error": f"experiment_type '{experiment_type}' is invalid — choose one of: {sorted(_VALID_EXPERIMENT_TYPES)}"
        }

    return await google_ads.create_experiment(
        token, customer_id, name, base_campaign_id,
        traffic_split_percent, start_date, end_date,
        suffix, exp_type, description,
        login_customer_id=login_customer_id,
    )


@mcp.tool()
async def google_ads_get_experiment(
    customer_id: str,
    experiment_id: str,
    login_customer_id: str = None,
) -> dict:
    """
    Get the current status and per-arm metrics of a Google Ads Campaign Experiment.

    Returns status, traffic split, dates, and per-arm breakdown of clicks,
    impressions, cost, conversions, CTR, and average CPC for both the
    control (base campaign) and treatment (experiment copy) arms.

    Args:
        customer_id: Google Ads customer ID (digits only, no dashes)
        experiment_id: Experiment ID returned by google_ads_create_experiment

    Returns:
        {experiment_id, name, status, traffic_split_percent, start_date, end_date,
         arms: [{arm, control, clicks, impressions, cost_micros, conversions, ctr, average_cpc_micros}]}
    """
    token = _token()
    if not token:
        return _no_token_error()

    customer_id = customer_id.replace("-", "").strip()
    if not customer_id.isdigit():
        return {"error": "customer_id must be numeric digits only"}
    if not experiment_id.strip().isdigit():
        return {"error": "experiment_id must be numeric"}

    return await google_ads.get_experiment(token, customer_id, experiment_id, login_customer_id=login_customer_id)


@mcp.tool()
async def google_ads_create_customer_audience(
    customer_id: str,
    name: str,
    description: str = "",
    gender_types: list = None,
    min_age: int = None,
    max_age: int = None,
    parental_statuses: list = None,
    household_incomes: list = None,
    user_list_ids: list = None,
    login_customer_id: str = None,
) -> dict:
    """
    Create a Customer-scoped Audience in Google Ads with demographic dimensions.
    Used primarily for Demand Gen campaign targeting. Returns the audience resource
    name which can then be attached to a Demand Gen ad group or used as a PMax signal.

    Args:
        customer_id: Google Ads customer ID
        name: Audience name (must be unique per customer)
        description: Optional description
        gender_types: List of genders to include. Valid values: MALE, FEMALE, UNDETERMINED
        min_age: Minimum age (integer, e.g. 18, 25, 35, 45, 55, 65)
        max_age: Maximum age (integer, e.g. 24, 34, 44, 54, 64)
        parental_statuses: List of parental status values.
            Valid values: PARENT, NOT_A_PARENT, UNDETERMINED
        household_incomes: List of income brackets (IncomeRangeTypeEnum):
            INCOME_RANGE_0_50 | INCOME_RANGE_50_60 | INCOME_RANGE_60_70 |
            INCOME_RANGE_70_80 | INCOME_RANGE_80_90 | INCOME_RANGE_90_UP |
            INCOME_RANGE_UNDETERMINED
        user_list_ids: List of remarketing user list IDs to include as segments
        NOTE: Age enum AGE_RANGE_* is unresolved for Customer Audience create
        (live 2026-07-20); prefer gender / parental / income, or min_age/max_age ints.

    Returns:
        {success, resource_name, audience_id}
    """
    token = _token()
    if not token:
        return _no_token_error()
    customer_id = customer_id.replace("-", "").strip()
    if not customer_id.isdigit():
        return {"error": "customer_id must be numeric digits only"}
    if not name or not name.strip():
        return {"error": "name is required"}
    return await google_ads.create_customer_audience(
        token, customer_id, name, description,
        gender_types, min_age, max_age, parental_statuses,
        household_incomes, user_list_ids,
        login_customer_id=login_customer_id,
    )


@mcp.tool()
async def google_ads_attach_audience_to_demand_gen_ad_group(
    customer_id: str,
    ad_group_id: str,
    audience_resource_name: str,
    login_customer_id: str = None,
) -> dict:
    """
    Attach a Customer Audience to a Demand Gen ad group as an audience criterion.
    This is the correct way to target demographics on Demand Gen — NOT add_audience_targeting
    (which uses user_list criterion type, unsupported on Demand Gen).

    Workflow:
        1. google_ads_create_customer_audience → get resource_name
        2. google_ads_attach_audience_to_demand_gen_ad_group with that resource_name

    Args:
        customer_id: Google Ads customer ID
        ad_group_id: Demand Gen ad group ID
        audience_resource_name: Audience resource name from google_ads_create_customer_audience
            Format: customers/{customer_id}/audiences/{audience_id}

    Returns:
        {success, resource_name}
    """
    token = _token()
    if not token:
        return _no_token_error()
    customer_id = customer_id.replace("-", "").strip()
    if not customer_id.isdigit():
        return {"error": "customer_id must be numeric digits only"}
    if not audience_resource_name.startswith("customers/"):
        return {"error": "audience_resource_name must be a full resource name like customers/{id}/audiences/{id}"}
    return await google_ads.attach_audience_to_demand_gen_ad_group(
        token, customer_id, ad_group_id, audience_resource_name,
        login_customer_id=login_customer_id,
    )


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    # httpx logs every request URL at INFO; keep it (and httpcore) at WARNING so
    # token-bearing URLs never reach the logs.
    for _noisy in ("httpx", "httpcore"):
        logging.getLogger(_noisy).setLevel(logging.WARNING)
    logging.basicConfig(level=logging.INFO)

    _inner = mcp.streamable_http_app()
    app = HeaderExtractMiddleware(_inner)

    uvicorn.run(
        app,
        host=os.environ.get("GOOGLE_TOOLS_HOST", "127.0.0.1"),
        port=int(os.environ.get("GOOGLE_TOOLS_PORT", "8812")),
        log_level="info",
        proxy_headers=True,
        forwarded_allow_ips="*",
    )
