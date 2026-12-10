"""
Meta Ads MCP Service
====================
A FastMCP HTTP server exposing Meta Ads tools.

Transport : streamable-http on port 8080
Endpoint  : POST /mcp

Authentication
--------------
The LLM Service forwards the Meta OAuth token as a custom HTTP header:
    X-META-TOKEN -> Meta Ads access token

Meta Tools (29 tools)
---------------------
meta_get_ad_accounts         - List all ad accounts for a user
meta_get_account_info        - Get detailed account information
meta_get_account_pages       - Get pages associated with an account
meta_get_campaigns           - List campaigns with optional status filter
meta_update_campaign         - Update campaign settings like name, status, objective, budget, etc.
meta_get_campaign_details    - Get detailed campaign info
meta_create_campaign         - Create a new campaign
meta_create_rf_prediction    - Create a Reach & Frequency prediction for RESERVED campaigns
meta_get_adsets              - List ad sets for account or campaign
meta_get_adset_details       - Get detailed ad set info
meta_create_adset            - Create a new ad set
meta_update_adset            - Update ad set settings
meta_get_ads                 - List ads with optional filters
meta_create_ad               - Create a new ad
meta_get_ad_details          - Get detailed ad info
meta_update_ad               - Update ad status or bid
meta_get_ad_creatives        - Get creative details for an ad
meta_create_ad_creative      - Create a new ad creative
meta_update_ad_creative      - Update an existing creative
meta_upload_ad_image         - Upload an image for use in creatives
meta_upload_ad_image_bytes   - Upload image bytes (base64) → image_hash
meta_upload_ad_video_bytes   - Upload video bytes (base64) → video_id
meta_get_ad_image            - Download and visualize an ad image
meta_get_insights            - Performance metrics for any object
meta_get_account_insights    - Account-level performance insights
meta_get_campaign_insights   - Campaign-level performance insights
meta_get_login_link          - Get Meta OAuth authentication link
meta_create_budget_schedule  - Create a high-demand budget schedule
meta_search_interests        - Search interest targeting options
meta_get_interest_suggestions- Get interest suggestions from existing
meta_validate_interests      - Validate interest names or IDs
meta_search_behaviors        - Get behavior targeting options
meta_search_demographics     - Get demographic targeting options
meta_search_geo_locations    - Search geographic locations
meta_search                  - Generic search across Meta objects
"""

import contextvars
import json
import os
import logging
import re
from typing import Annotated

import uvicorn
from mcp.server.fastmcp import FastMCP
from pydantic import Field
from mcp.server.transport_security import TransportSecuritySettings

from platforms import meta
from constants.constant import (
    TREE_FILTER_STATUSES, TREE_LEVELS, TREE_PAGE_DEFAULT_LIMIT, TREE_PAGE_MAX_LIMIT,
)
import healing
import upstream_trace
import validators

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Contextvar: stores request headers for the duration of each HTTP request.
# ---------------------------------------------------------------------------
_request_headers: contextvars.ContextVar[dict] = contextvars.ContextVar(
    "request_headers", default={}
)


def _get_token(header_name: str) -> str:
    """Read a platform token from the current request's headers."""
    return _request_headers.get({}).get(header_name.lower(), "")


# ---------------------------------------------------------------------------
# Pure-ASGI middleware — no BaseHTTPMiddleware, contextvars are reliable
# ---------------------------------------------------------------------------
class HeaderExtractMiddleware:
    """Inject request headers into a contextvar for the duration of the request."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            raw = {
                k.decode().lower(): v.decode()
                for k, v in scope.get("headers", [])
            }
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
    "Meta Ads MCP",
    stateless_http=True,
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=False,
    ),
)

_NO_META = "Meta Ads is not connected. Ask the user to connect it from the Platforms page."

def _meta_token() -> str:
   return _get_token("x-meta-token")

# ---------------------------------------------------------------------------
# Validation constants — defined in validators.py (single source of truth for
# all valid-value sets) and imported here so the _check_enum call sites below
# keep referencing the bare names unchanged.
# ---------------------------------------------------------------------------
from validators import (  # noqa: E402
    _VALID_OBJECTIVES,
    _VALID_CAMPAIGN_STATUSES,
    _VALID_ADSET_STATUSES,
    _VALID_AD_STATUSES,
    _VALID_OPTIMIZATION_GOALS,
    _VALID_BILLING_EVENTS,
    _VALID_BID_STRATEGIES,
    _VALID_CTA_TYPES,
    _VALID_INSIGHTS_LEVELS,
    _VALID_BUDGET_VALUE_TYPES,
    _VALID_DEMOGRAPHIC_CLASSES,
    _VALID_STATUS_FILTERS,
    _VALID_LOCATION_TYPES,
    _VALID_INSIGHTS_PRESETS,
    _VALID_DESTINATION_TYPES,
    _VALID_CATALOG_VERTICALS,
)

# ---------------------------------------------------------------------------
# Response builders
# ---------------------------------------------------------------------------

def _err(message: str, code: str = "VALIDATION_ERROR", error_type: str = "validation") -> dict:
    return {"success": False, "error": {"message": message, "code": code, "type": error_type}}


def _wrap(result: dict, healed_fields: list[str] | None = None) -> dict:
    """Normalize a meta.py result into the standard envelope with error healing."""
    return healing.wrap_result(result, healed_fields=healed_fields)


# Most ids one bulk-insights call accepts. Enforced on the parameter schema, so
# FastMCP rejects a bigger list BEFORE the account-access guard resolves the
# owner of every id: a 5,985-id call spent minutes in owner lookups and outlived
# the caller's 90 s limit (2026-10-16). Insights for every campaign / ad set / ad
# of an account come from ONE meta_get_insights(level=...) call instead.
_BULK_MAX_IDS = 200
_BULK_IDS_HINT = (
    f"At most {_BULK_MAX_IDS} ids per call. For EVERY campaign / ad set / ad of an "
    "account, don't list ids: call meta_get_insights(object_id=<act_id>, "
    "level='campaign'|'adset'|'ad') — it returns all rows."
)
_BulkIds = Annotated[list, Field(min_length=1, max_length=_BULK_MAX_IDS, description=_BULK_IDS_HINT)]


def _full_list(res: dict) -> dict:
    """List-tool envelope over a meta.py result that already holds EVERY row.

    meta.py follows Meta's paging to the end of the edge (`_drain`), so there is
    no ceiling here: a cap is the same silent truncation one order of magnitude
    up. `total_fetched` / `truncated` / `next_cursor` keep the old contract;
    `truncated` is true when a later page failed (`partial`) or when the caller's
    own `max_results` stopped the fetch while more rows exist (`has_more`).
    """
    if isinstance(res, dict) and not res.get("error"):
        res["total_fetched"] = len(res.get("data") or [])
        res["truncated"] = bool(res.get("partial") or res.get("has_more"))
        res["next_cursor"] = None
    return res


def _check_max_results(max_results: int | None) -> str | None:
    if max_results is not None and int(max_results) < 1:
        return "max_results must be >= 1 (omit it to get every row)"
    return None


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------

def _check_account_id(account_id: str) -> str | None:
    """Return error message string, or None if valid."""
    if not account_id or not account_id.strip():
        return "account_id is required. Call meta_get_ad_accounts to get the list of available ad account IDs."
    if account_id == "me":
        return None
    if not account_id.startswith("act_"):
        return f"Invalid account_id '{account_id}' — must be in format '<act_XXXXXXXXX>'. Call meta_get_ad_accounts to get the correct account ID."
    if not account_id[4:].isdigit():
        return f"Invalid account_id '{account_id}' — numeric part must contain only digits. Call meta_get_ad_accounts to get the correct account ID."
    return None


def _as_dict(v):
    """Object-shaped arg that may arrive as a JSON string."""
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return None
    return v


def _as_list(v):
    """List-shaped arg that may arrive as a JSON string."""
    if isinstance(v, str):
        try:
            parsed = json.loads(v)
        except ValueError:
            return None
        return parsed if isinstance(parsed, list) else None
    return v


def _check_numeric_id(field: str, value: str) -> str | None:
    if not value or not str(value).strip().isdigit():
        return f"Invalid {field} '{value}' — must be a numeric string"
    return None


def _check_enum(field: str, value: str, valid: frozenset) -> str | None:
    if value not in valid:
        return f"Invalid {field} '{value}' — must be one of: {', '.join(sorted(valid))}"
    return None


_PERIOD_RANGE_RE = re.compile(r"^\s*(\d{4}-\d{2}-\d{2})\s*(?:to|\.\.|,)\s*(\d{4}-\d{2}-\d{2})\s*$")


def _check_period(field: str, value: str) -> str | None:
    """A comparison period may be a date_preset OR an explicit
    'YYYY-MM-DD to YYYY-MM-DD' range. Validates form only (not intent)."""
    m = _PERIOD_RANGE_RE.match(value or "")
    if m:
        if m.group(1) > m.group(2):
            return f"Invalid {field} range — start {m.group(1)} is after end {m.group(2)}"
        return None
    if value in _VALID_INSIGHTS_PRESETS:
        return None
    return (
        f"Invalid {field} '{value}' — must be a date_preset "
        f"({', '.join(sorted(_VALID_INSIGHTS_PRESETS))}) "
        "or an explicit range 'YYYY-MM-DD to YYYY-MM-DD'"
    )


def _check_iso8601(field: str, value: str) -> str | None:
    try:
        from datetime import datetime
        datetime.fromisoformat(value.replace("Z", "+00:00"))
        return None
    except (ValueError, AttributeError):
        return f"Invalid {field} '{value}' — must be ISO 8601 (e.g. '2024-01-15T10:00:00+05:30')"


def _check_positive_int(field: str, value: int) -> str | None:
    if not isinstance(value, int) or value <= 0:
        return f"Invalid {field} — must be a positive integer, got {value!r}"
    return None


# ===========================================================================
# META ADS TOOLS
# ===========================================================================

@mcp.tool()
async def meta_get_ad_accounts(
    limit: int = 100,
    user_id: str = "me",
    after: str | None = None,
    max_results: int | None = None,
) -> dict:
    """
    List all Meta Ads accounts accessible by the authenticated user.

    Returns the COMPLETE set by default — the server follows Meta's pagination
    to the end and merges every page: {data:[...], total_fetched, truncated}.
    `limit` is only the per-request page size. Pass `max_results` ONLY when the
    user asked for a specific number ("show 5 campaigns"): the fetch then stops
    at that many rows and `truncated`/`has_more` is true if more exist.
    Otherwise `truncated` is true only if a later page failed (`partial`).

    Args:
        user_id: Meta user ID or 'me' for the current user (default: 'me')
        limit: Accounts per page, 1–200.
        after: Optional cursor to start from; pages are still followed to the end.
        max_results: Optional total cap — only when the user asked for N accounts.

    Returns:
        {success, data: {data: [{id, name, account_status, currency, ...}], total_fetched, truncated}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if limit < 1 or limit > 200:
        return _err("limit must be between 1 and 200", "INVALID_LIMIT")
    logger.info("meta_get_ad_accounts user_id=%s limit=%d after=%s max_results=%s", user_id, limit, after, max_results)
    if err := _check_max_results(max_results):
        return _err(err, "INVALID_MAX_RESULTS")
    return _wrap(_full_list(await meta.get_ad_accounts(token, user_id=user_id, limit=limit, after=after, max_rows=max_results)))


@mcp.tool()
async def meta_get_account_info(account_id: str) -> dict:
    """
    Get detailed information for a specific Meta Ads account.

    Args:
        account_id: Meta Ads account ID (format: act_XXXXXXXXX)

    Returns:
        {success, data: {id, name, account_status, currency, balance, amount_spent, ...}}

    Note: Monetary fields (amount_spent, spend_cap, balance) are in MAJOR currency units
    as indicated by the currency field. Example: amount_spent=90500 in an INR account
    means ₹90,500 (not paise). Always read the currency field alongside spend values.
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_account_id(account_id):
        return _err(err)
    logger.info("meta_get_account_info account_id=%s", account_id)
    return _wrap(await meta.get_account_info(token, account_id))


@mcp.tool()
async def meta_bulk_get_account_info(account_ids: list) -> dict:
    """
    Get detailed information for multiple Meta Ads accounts in one call.

    Args:
        account_ids: List of Meta Ads account IDs, each format act_XXXXXXXXX
                     (e.g. ['act_123456', 'act_789012'])

    Returns:
        {account_id: {id, name, account_status, currency, balance, ...}, ...}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if not account_ids:
        return _err("account_ids is required and must not be empty")
    invalid = [aid for aid in account_ids if _check_account_id(aid)]
    if invalid:
        return _err(
            f"Invalid account_id(s): {invalid} — each must be format 'act_XXXXXXXXX'"
        )
    logger.info("meta_bulk_get_account_info count=%d", len(account_ids))
    return await meta.bulk_get_account_info(token, account_ids)


@mcp.tool()
async def meta_get_account_pages(account_id: str) -> dict:
    """
    Get Facebook Pages and Instagram business accounts linked to the user.

    Args:
        account_id: Meta Ads account ID (format: act_XXXXXXXXX) or 'me' for all user pages

    Returns:
        {success, data: {
            facebook_pages: [{id, name, category, fan_count, ...}],
            instagram_accounts: [{id, facebook_page_id, name}]
        }}

    Note: instagram_accounts[].id is the Instagram business account ID (use this for
    creative and insight calls). instagram_accounts[].facebook_page_id is the parent
    Facebook page. Only pages with a connected Instagram business account are included.
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_account_id(account_id):
        return _err(err)
    logger.info("meta_get_account_pages account_id=%s", account_id)
    return _wrap(await meta.get_account_pages(token, account_id))


@mcp.tool()
async def meta_list_pixels(account_id: str) -> dict:
    """
    List the Meta Pixels on an ad account (for OFFSITE_CONVERSIONS / VALUE ad sets,
    whose promoted_object needs a pixel_id).

    Args:
        account_id: Meta Ads account ID (format: act_XXXXXXXXX)

    Returns:
        {success, data: {data: [{id, name}]}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_account_id(account_id):
        return _err(err)
    logger.info("meta_list_pixels account_id=%s", account_id)
    return _wrap(await meta.list_pixels(token, account_id))


@mcp.tool()
async def meta_list_catalogs(account_id: str) -> dict:
    """
    List the Product Catalogs an ad account can promote, for resolving a catalog
    NAME to the promoted_object.product_catalog_id a Sales campaign needs.

    Checks the ad account's own edge first, then the user's businesses
    (catalogs are owned by a business, not by an ad account).

    Args:
        account_id: Meta Ads account ID (format: act_XXXXXXXXX)

    Returns:
        {success, data: {data: [{id, name, product_count}]}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_account_id(account_id):
        return _err(err)
    logger.info("meta_list_catalogs account_id=%s", account_id)
    return _wrap(await meta.list_catalogs(token, account_id))


@mcp.tool()
async def meta_list_product_sets(catalog_id: str) -> dict:
    """
    List the Product Sets inside one Product Catalog, for resolving a product-set
    NAME to the id an Advantage+ catalog ad set or creative needs.

    Args:
        catalog_id: Meta Product Catalog ID (numeric string)

    Returns:
        {success, data: {data: [{id, name, product_count}]}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_numeric_id("catalog_id", catalog_id):
        return _err(err)
    logger.info("meta_list_product_sets catalog_id=%s", catalog_id)
    return _wrap(await meta.list_product_sets(token, catalog_id))


@mcp.tool()
async def meta_create_catalog(
    account_id: str,
    name: str,
    vertical: str = "commerce",
) -> dict:
    """
    Create a Product Catalog for Advantage+ catalog ads (Dynamic Product Ads).

    The catalog is created on the Business Manager that owns the ad account —
    catalogs are business-owned, not account-owned — and the business is
    resolved automatically from account_id.

    Add products afterwards with meta_upload_catalog_products. Note the
    automatic "All Products" product set does NOT exist until the catalog has
    products, so upload before selecting a product set.

    Args:
        account_id: Meta Ads account ID (format: act_XXXXXXXXX)
        name: Catalog name
        vertical: Catalog type, LOWERCASE (default "commerce"). "COMMERCE" is
                  rejected by Meta.

    Returns:
        {success, data: {id, business_id}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_account_id(account_id):
        return _err(err)
    if not str(name or "").strip():
        return _err("name is required", "MISSING_PARAM", "validation")
    vertical = str(vertical or "commerce").strip()
    if err := _check_enum("vertical", vertical, _VALID_CATALOG_VERTICALS):
        return _err(err, "INVALID_ENUM", "validation")
    logger.info("meta_create_catalog account_id=%s name=%s vertical=%s",
                account_id, name, vertical)
    return _wrap(await meta.create_catalog(token, account_id, name, vertical))


@mcp.tool()
async def meta_upload_catalog_products(
    catalog_id: str,
    products: list,
) -> dict:
    """
    Upsert products into a Product Catalog (Catalog Batch API).

    Each row needs `retailer_id` (your SKU — the key upserts match on) plus the
    product fields. Field names: name, description, price, currency,
    availability, condition, url, image_url, brand. `link`/`image_link` (the
    feed-file names) are accepted and renamed automatically.

    IMPORTANT — `price` is in the currency's MINOR units, and how many decimals
    that is depends on the currency: 2 for most (INR/USD 450.00 -> 45000), 0 for
    JPY/KRW and the other zero-decimal currencies (450 -> 450), 3 for KWD/BHD
    (450 -> 450000). A flat x100 overbills a JPY catalog by a hundred times.
    Always send `currency`; omitting it silently defaults to USD.

    Meta enforces almost nothing: a row with only retailer_id creates a product
    with every other field null. Validate before calling.

    Args:
        catalog_id: Meta Product Catalog ID
        products: list of row objects, each with retailer_id + product fields

    Returns:
        {success, data: {handles, validation_status, rows_submitted,
                         rows_rejected}}
        `validation_status` names each REJECTED row by retailer_id with a
        readable message; `handles` are accepted rows still processing —
        poll meta_check_catalog_upload.
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if not str(catalog_id or "").strip():
        return _err("catalog_id is required", "MISSING_PARAM", "validation")
    if not isinstance(products, list) or not products:
        return _err("products must be a non-empty list", "MISSING_PARAM",
                    "validation")
    logger.info("meta_upload_catalog_products catalog_id=%s rows=%d",
                catalog_id, len(products))
    return _wrap(await meta.catalog_batch_upsert(token, catalog_id, products))


@mcp.tool()
async def meta_create_catalog_from_feed(
    account_id: str,
    name: str,
    products: list,
    vertical: str = "commerce",
    product_set_name: str | None = None,
) -> dict:
    """
    Create a ready-to-use Product Catalog from parsed spreadsheet rows in ONE
    call: creates the catalog, uploads the products, and creates a Product Set
    containing them.

    Use this for "build me a catalog from this file". The three steps are one
    logical operation — a catalog with no products cannot run an ad, and the
    automatic "All Products" set is only eventually consistent, so a usable set
    is created explicitly.

    `price` on each row is in the currency's MINOR units — 2 decimals for most
    (450.00 -> 45000), 0 for JPY/KRW (450 -> 450), 3 for KWD/BHD (450 -> 450000) —
    and `currency` is required (Meta silently defaults to USD without it).

    Args:
        account_id: Meta Ads account ID (format: act_XXXXXXXXX)
        name: Catalog name
        products: list of row objects, each with retailer_id + product fields
        vertical: lowercase catalog type (default "commerce")
        product_set_name: optional name for the created set

    Returns:
        {success, data: {catalog_id, product_set_id, rows_uploaded,
                         rows_rejected, rejected_rows, confirmation_link}}
        On a partial failure the ids that were created are still returned
        alongside the error, with `step_failed` naming the stage.
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_account_id(account_id):
        return _err(err)
    if not str(name or "").strip():
        return _err("name is required", "MISSING_PARAM", "validation")
    if not isinstance(products, list) or not products:
        return _err("products must be a non-empty list", "MISSING_PARAM", "validation")
    vertical = str(vertical or "commerce").strip()
    if err := _check_enum("vertical", vertical, _VALID_CATALOG_VERTICALS):
        return _err(err, "INVALID_ENUM", "validation")
    logger.info("meta_create_catalog_from_feed account_id=%s name=%s rows=%d",
                account_id, name, len(products))
    return _wrap(await meta.create_catalog_from_feed(
        token, account_id, name, products, vertical, product_set_name))


@mcp.tool()
async def meta_create_product_set(
    catalog_id: str,
    name: str,
    retailer_ids: list | None = None,
) -> dict:
    """
    Create a Product Set on a catalog, containing the given SKUs.

    Use this after meta_upload_catalog_products when the ad set needs a product
    set immediately: the automatic "All Products" set is only eventually
    consistent and may not exist for minutes after an upload.

    Args:
        catalog_id: Meta Product Catalog ID
        name: Product set name
        retailer_ids: SKUs the set should contain (the retailer_id values just
                      uploaded). Required.

    Returns:
        {success, data: {id}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if not str(catalog_id or "").strip():
        return _err("catalog_id is required", "MISSING_PARAM", "validation")
    if not str(name or "").strip():
        return _err("name is required", "MISSING_PARAM", "validation")
    if not retailer_ids:
        return _err("retailer_ids is required", "MISSING_PARAM", "validation")
    logger.info("meta_create_product_set catalog_id=%s name=%s skus=%d",
                catalog_id, name, len(retailer_ids))
    return _wrap(await meta.create_product_set(token, catalog_id, name, retailer_ids))


@mcp.tool()
async def meta_check_catalog_upload(catalog_id: str, handle: str) -> dict:
    """
    Check the status of a catalog product upload started by
    meta_upload_catalog_products.

    Args:
        catalog_id: Meta Product Catalog ID
        handle: a handle returned in that call's `handles` list

    Returns:
        {success, data: {data: [{handle, status, errors_total_count, errors,
                                 warnings, ids_of_invalid_requests}]}}
        `status` is "finished" once processing completes.
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if not str(catalog_id or "").strip():
        return _err("catalog_id is required", "MISSING_PARAM", "validation")
    if not str(handle or "").strip():
        return _err("handle is required", "MISSING_PARAM", "validation")
    logger.info("meta_check_catalog_upload catalog_id=%s", catalog_id)
    return _wrap(await meta.check_batch_status(token, catalog_id, handle))


@mcp.tool()
async def meta_list_apps(account_id: str) -> dict:
    """
    List the apps an ad account can promote, for resolving an app NAME to the
    promoted_object.application_id an App-promotion or catalog-app ad set needs.

    Uses advertisable_applications (the wide edge), not applications.

    Args:
        account_id: Meta Ads account ID (format: act_XXXXXXXXX)

    Returns:
        {success, data: {data: [{id, name, object_store_urls}]}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_account_id(account_id):
        return _err(err)
    logger.info("meta_list_apps account_id=%s", account_id)
    return _wrap(await meta.list_apps(token, account_id))


@mcp.tool()
async def meta_get_app(account_id: str, application_id: str) -> dict:
    """
    One app's store links (object_store_urls), for a "Website and app" ad set
    whose app store URL was left blank — the same links Ads Manager fills in.

    Reads the app itself, so an app shared through a partnership (and absent from
    meta_list_apps) still answers.

    Args:
        account_id: Meta Ads account ID the app will be promoted from (act_XXXXXXXXX)
        application_id: Meta app ID (numeric string)

    Returns:
        {success, data: {id, name, object_store_urls: {google_play, itunes, ...}}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_account_id(account_id):
        return _err(err)
    if err := _check_numeric_id("application_id", application_id):
        return _err(err)
    logger.info("meta_get_app account_id=%s application_id=%s", account_id, application_id)
    return _wrap(await meta.get_app(token, application_id))


@mcp.tool()
async def meta_search_ad_locales(query: str, limit: int = 25) -> dict:
    """
    Search Meta's ad LOCALES by language name, for turning a typed language into
    the integer key targeting.locales takes ("English (US)" is 6, not "English").

    Args:
        query: language name to search for (e.g. "English", "Hindi")
        limit: maximum matches to return (default 25)

    Returns:
        {success, data: {data: [{key, name}]}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if not str(query or "").strip():
        return _err("query is required", "INVALID_QUERY", "validation")
    logger.info("meta_search_ad_locales query=%r", query)
    return _wrap(await meta.search_ad_locales(token, query, limit=limit))


@mcp.tool()
async def meta_list_custom_audiences(account_id: str, limit: int = 500) -> dict:
    """
    List an ad account's Custom and Lookalike audiences, for turning audience
    NAMES into the targeting.custom_audiences[].id / excluded_custom_audiences[].id
    shape Meta takes.

    Args:
        account_id: Meta Ads account ID (format: act_XXXXXXXXX)
        limit: maximum audiences to return (default 500)

    Returns:
        {success, data: {data: [{id, name, subtype}]}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_account_id(account_id):
        return _err(err)
    logger.info("meta_list_custom_audiences account_id=%s", account_id)
    return _wrap(await meta.list_custom_audiences(token, account_id, limit=limit))


@mcp.tool()
async def meta_list_custom_conversions(account_id: str, limit: int = 500) -> dict:
    """
    List an ad account's Custom Conversions — the saved, rule-based conversion
    objects an ad set can optimise for via promoted_object.custom_conversion_id.

    A Custom Conversion is NOT the same as a custom-named pixel event
    (promoted_object.custom_event_str); both read back as custom_event_type
    "OTHER", but only this one is a stored object with its own id and name.

    Args:
        account_id: Meta Ads account ID (format: act_XXXXXXXXX)
        limit: maximum conversions to return (default 500)

    Returns:
        {success, data: {data: [{id, name, custom_event_type, rule}]}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_account_id(account_id):
        return _err(err)
    logger.info("meta_list_custom_conversions account_id=%s", account_id)
    return _wrap(await meta.list_custom_conversions(token, account_id, limit=limit))


@mcp.tool()
async def meta_get_campaigns(
    account_id: str,
    limit: int = 100,
    status_filter: str = "",
    after: str | None = None,
    name_filter: str | None = None,
    max_results: int | None = None,
) -> dict:
    """
    List campaigns for a Meta Ads account.

    Returns the COMPLETE set by default — the server follows Meta's pagination
    to the end and merges every page: {data:[...], total_fetched, truncated}.
    `limit` is only the per-request page size. Pass `max_results` ONLY when the
    user asked for a specific number ("show 5 campaigns"): the fetch then stops
    at that many rows and `truncated`/`has_more` is true if more exist.
    Otherwise `truncated` is true only if a later page failed (`partial`).

    To find a campaign by name, pass name_filter — it does a server-side substring match
    (Meta filtering API, CONTAIN), so you DON'T fetch every campaign and match in the model.
    Use this to resolve a campaign name → id before fetching insights.
    DO NOT pass metric conditions (like 'spend > 0') into name_filter. name_filter is STRICTLY for the campaign's title.

    Args:
        account_id:   Meta Ads account ID (format: act_XXXXXXXXX)
        limit:        Campaigns per request (page size), 1–200. Normally omit — it does NOT cap the total; use max_results for that.
        status_filter: Filter by status — '' (all), ACTIVE, PAUSED, DELETED, ARCHIVED
        after:        Optional cursor to start from; pages are still followed to the end. Normally omit.
        name_filter:  Optional case-insensitive substring of the campaign name (server-side CONTAIN match).

    Returns:
        {success, data: {data: [{id, name, status, objective, daily_budget, ...}], total_fetched, truncated}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_account_id(account_id):
        return _err(err)
    if limit < 1 or limit > 200:
        return _err("limit must be between 1 and 200", "INVALID_LIMIT")
    if status_filter and (err := _check_enum("status_filter", status_filter, _VALID_STATUS_FILTERS - {""})):
        return _err(err)
    logger.info(
        "meta_get_campaigns account_id=%s limit=%d status_filter=%s after=%s name_filter=%s max_results=%s",
        account_id, limit, status_filter, after, name_filter, max_results,
    )
    # meta.get_campaigns follows every page (name_filter matches included).
    if err := _check_max_results(max_results):
        return _err(err, "INVALID_MAX_RESULTS")
    return _wrap(_full_list(await meta.get_campaigns(
        token, account_id, limit=limit, status_filter=status_filter, after=after, name_filter=name_filter,
        max_rows=max_results,
    )))


@mcp.tool()
async def meta_get_campaign_details(campaign_id: str) -> dict:
    """
    Get full details for a single campaign.

    Args:
        campaign_id: Meta Ads campaign ID (numeric string)

    Returns:
        {success, data: {id, name, status, objective, bid_strategy, ...}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_numeric_id("campaign_id", campaign_id):
        return _err(err)
    logger.info("meta_get_campaign_details campaign_id=%s", campaign_id)
    return _wrap(await meta.get_campaign_details(token, campaign_id))


@mcp.tool()
async def meta_get_campaigns_budget(campaign_ids: list[str]) -> dict:
    """
    Get budget type and value for one or multiple Meta Ads campaigns.
    Returns budget_type (daily | lifetime | unknown) and budget_value in paise for each campaign.

    Args:
        campaign_ids: List of one or more Meta Ads campaign IDs
    """
    token = _meta_token()
    if not token:
        return {"error": _NO_META}
    return await meta.get_campaigns_budget(token, campaign_ids)


@mcp.tool()
async def meta_bulk_get_campaign_details(campaign_ids: list) -> dict:
    """
    Get full details for multiple campaigns in one call.

    Args:
        campaign_ids: List of Meta Ads campaign IDs (numeric strings,
                      e.g. ['120213...', '120214...']). Use meta_get_campaigns to look up IDs.

    Returns:
        {campaign_id: {id, name, status, objective, bid_strategy, ...}, ...}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if not campaign_ids:
        return _err("campaign_ids is required and must not be empty")
    invalid = [cid for cid in campaign_ids if not str(cid).strip().isdigit()]
    if invalid:
        return _err(
            f"Invalid campaign_id(s): {invalid} — must be numeric strings. "
            "Use meta_get_campaigns to look up the correct IDs."
        )
    logger.info("meta_bulk_get_campaign_details count=%d", len(campaign_ids))
    return await meta.bulk_get_campaign_details(token, campaign_ids)


@mcp.tool()
async def meta_create_campaign(
    account_id: str,
    name: str,
    objective: str,
    status: str = "PAUSED",
    special_ad_categories: list | None = None,
    daily_budget: int | None = None,
    lifetime_budget: int | None = None,
    bid_strategy: str | None = "LOWEST_COST_WITHOUT_CAP",
    is_adset_budget_sharing_enabled: bool = False,
    buying_type: str | None = None,
    start_time: str | None = None,
    stop_time: str | None = None,
    spend_cap: int | None = None,
    pacing_type: list | str | None = None,
    promoted_object: dict | str | None = None,
) -> dict:
    """
    Create a new Meta Ads campaign.

    Args:
        account_id: Meta Ads account ID (format: act_XXXXXXXXX)
        name: Campaign name (required, non-empty)
        objective: OUTCOME_AWARENESS | OUTCOME_TRAFFIC | OUTCOME_ENGAGEMENT |
                   OUTCOME_LEADS | OUTCOME_SALES | OUTCOME_APP_PROMOTION
        status: ACTIVE | PAUSED (default: PAUSED — recommended for review before launch)
        special_ad_categories: ['FINANCIAL_PRODUCTS_SERVICES', 'EMPLOYMENT', 'HOUSING'] or [] (required by Meta)
        daily_budget: Daily budget in account currency subunits (e.g. 10000 = ₹100)
                      Mutually exclusive with lifetime_budget
        lifetime_budget: Lifetime budget in account currency subunits
                         Mutually exclusive with daily_budget
        bid_strategy: LOWEST_COST_WITHOUT_CAP (default) | LOWEST_COST_WITH_BID_CAP |
                      COST_CAP | LOWEST_COST_WITH_MIN_ROAS
        buying_type: AUCTION (default) | RESERVED (Reach & Frequency — requires account
                     allowlisting and a scheduled flight window with start_time/stop_time)
        start_time: ISO 8601 datetime for campaign start (required for RESERVED).
                    With no offset it is read as the AD ACCOUNT's wall clock — the
                    time Ads Manager displays — and stamped before sending. Pass an
                    explicit offset ('2026-01-15T10:00:00+05:30') to override.
        stop_time: ISO 8601 datetime for campaign end (required for RESERVED); same
                   timezone handling as start_time
        spend_cap: Campaign spending limit — a lifetime ceiling on total campaign spend,
                   in account-currency subunits (e.g. 1000000 = ₹10,000). Independent of
                   daily_budget / lifetime_budget; Meta pauses the campaign when hit.
        promoted_object: Advantage+ catalog ads (Dynamic Product Ads) — attach a
                     catalog to this Sales campaign, e.g. {"product_catalog_id": "..."}.
                     Live-verified 2026-07: this is where the catalog is attached
                     (the campaign), not the ad set.
        pacing_type: ["day_parting"] when this campaign-budget (CBO) campaign's ad
                     sets use ad scheduling (adset_schedule). Must be set here —
                     Meta does not allow adding it to an existing campaign.

    Returns:
        {success, data: {id: "<campaign_id>"}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")

    # Normalize enums and account_id before validation
    normalized, healed = healing.normalize_inputs(
        account_id=account_id,
        status=status,
        objective=objective,
        bid_strategy=bid_strategy,
        name=name,
        special_ad_categories=special_ad_categories,
    )
    account_id = normalized.get("account_id", account_id)
    status = normalized.get("status", status)
    objective = normalized.get("objective", objective)
    bid_strategy = normalized.get("bid_strategy", bid_strategy)
    name = normalized.get("name", name)
    special_ad_categories = normalized.get("special_ad_categories", special_ad_categories)

    if err := _check_account_id(account_id):
        return _err(err)
    if not name:
        return _err("name is required and cannot be empty")
    if err := _check_enum("objective", objective, _VALID_OBJECTIVES):
        return _err(err)
    if err := _check_enum("status", status, _VALID_CAMPAIGN_STATUSES):
        return _err(err)
    if buying_type and (err := _check_enum("buying_type", buying_type, {"AUCTION", "RESERVED"})):
        return _err(err)
    if buying_type == "RESERVED":
        bid_strategy = None  # R&F campaigns use fixed CPM — no auction bid strategy
    if daily_budget is not None and lifetime_budget is not None:
        return _err("Provide either daily_budget or lifetime_budget, not both", "MUTUALLY_EXCLUSIVE")
    if daily_budget is not None and (err := _check_positive_int("daily_budget", daily_budget)):
        return _err(err)
    if lifetime_budget is not None and (err := _check_positive_int("lifetime_budget", lifetime_budget)):
        return _err(err)
    if bid_strategy and (err := _check_enum("bid_strategy", bid_strategy, _VALID_BID_STRATEGIES)):
        return _err(err)
    if spend_cap is not None and (err := _check_positive_int("spend_cap", spend_cap)):
        return _err(err)
    if isinstance(promoted_object, str):
        try:
            promoted_object = json.loads(promoted_object) if promoted_object.strip() else None
        except json.JSONDecodeError:
            return _err("promoted_object must be a JSON object, e.g. {\"product_catalog_id\": \"...\"}",
                        "INVALID_PROMOTED_OBJECT")
    if isinstance(pacing_type, str):
        try:
            pacing_type = json.loads(pacing_type)
        except json.JSONDecodeError:
            pacing_type = [pacing_type]

    logger.info("meta_create_campaign account=%s name=%s objective=%s status=%s buying_type=%s "
                "spend_cap=%s pacing_type=%s healed=%s",
                account_id, name, objective, status, buying_type, spend_cap, pacing_type, healed)
    return _wrap(await meta.create_campaign(
        token,
        account_id,
        name=name,
        objective=objective,
        status=status,
        special_ad_categories=special_ad_categories,
        daily_budget=daily_budget,
        lifetime_budget=lifetime_budget,
        bid_strategy=bid_strategy,
        is_adset_budget_sharing_enabled=is_adset_budget_sharing_enabled,
        buying_type=buying_type,
        start_time=start_time,
        stop_time=stop_time,
        spend_cap=spend_cap,
        pacing_type=pacing_type or None,
        promoted_object=promoted_object or None,
    ), healed_fields=healed or None)


@mcp.tool()
async def meta_create_rf_prediction(
    account_id: str,
    objective: str,
    start_time: int,
    stop_time: int,
    target_spec: dict,
    frequency_cap: int,
    prediction_mode: str = "REACH",
    reach: int | None = None,
    budget: int | None = None,
    target_frequency_reset_period: int | None = None,
    destination_id: str | None = None,
    destination_ids: list | None = None,
    optimization_goal: str | None = None,
    buying_type: str | None = None,
    campaign_group_id: str | None = None,
    frequency_control: str = "cap",
) -> dict:
    """
    Create a Meta Reach & Frequency prediction (reserves an audience for a
    RESERVED campaign). The returned id is passed to meta_create_adset as
    rf_prediction_id.

    Meta links budget <-> reach via prediction_mode:
      - REACH:  supply `reach`, Meta predicts the budget.
      - BUDGET: supply `budget`, Meta predicts the reach.

    Args:
        account_id: Meta Ads account ID (format: act_XXXXXXXXX)
        objective: Campaign objective (only OUTCOME_AWARENESS / OUTCOME_ENGAGEMENT
                   support RESERVED buying)
        start_time: Campaign flight start as Unix epoch seconds
        stop_time: Campaign flight end as Unix epoch seconds
        target_spec: Targeting dict (geo_locations, age_min, genders, ...)
        frequency_cap: Max times one person sees the ad within the reset period
        prediction_mode: REACH (default) | BUDGET — which value the user is driving
        reach: Target unique reach (required when prediction_mode=REACH)
        budget: Total budget in account subunits (required when prediction_mode=BUDGET)
        target_frequency_reset_period: Frequency-cap reset window in days (writable input field)
        frequency_control: "cap" (default — frequency_cap = MAX times per window) or
                   "target" (is_balanced_frequency — frequency_cap value is the AVERAGE
                   target frequency; requires optimization_goal REACH/THRUPLAY)
        destination_id: Promoted Page ID (required for some objectives)

    Returns:
        {success, data: {id, reach, budget, status}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")

    normalized, healed = healing.normalize_inputs(
        account_id=account_id,
        objective=objective,
    )
    account_id = normalized.get("account_id", account_id)
    objective = normalized.get("objective", objective)

    if err := _check_account_id(account_id):
        return _err(err)
    if err := _check_enum("objective", objective, _VALID_OBJECTIVES):
        return _err(err)
    mode = (prediction_mode or "REACH").upper()
    if err := _check_enum("prediction_mode", mode, frozenset({"REACH", "BUDGET"})):
        return _err(err)
    if err := _check_positive_int("frequency_cap", frequency_cap):
        return _err(err)
    if mode == "REACH":
        if reach is None:
            return _err("reach is required when prediction_mode=REACH", "MISSING_REACH")
        if err := _check_positive_int("reach", reach):
            return _err(err)
    else:
        if budget is None:
            return _err("budget is required when prediction_mode=BUDGET", "MISSING_BUDGET")
        if err := _check_positive_int("budget", budget):
            return _err(err)
    if not target_spec or not isinstance(target_spec, dict):
        return _err("target_spec must be a non-empty dict", "INVALID_TARGETING")

    logger.info(
        "meta_create_rf_prediction account=%s objective=%s mode=%s reach=%s budget=%s healed=%s",
        account_id, objective, mode, reach, budget, healed,
    )
    return _wrap(await meta.create_rf_prediction(
        token,
        account_id,
        objective=objective,
        start_time=start_time,
        stop_time=stop_time,
        target_spec=target_spec,
        frequency_cap=frequency_cap,
        # meta.create_rf_prediction always uses Meta prediction_mode=1 internally
        # (the only mode that computes on this account) and reads the answer from
        # the curve. It infers REACH vs BUDGET intent from which value is set:
        # pass reach (REACH) or budget (BUDGET); the other stays None.
        reach=reach if mode == "REACH" else None,
        budget=budget if mode == "BUDGET" else None,
        target_frequency_reset_period=target_frequency_reset_period,
        destination_id=destination_id,
        destination_ids=destination_ids,
        optimization_goal=optimization_goal,
        buying_type=buying_type,
        campaign_group_id=campaign_group_id,
        frequency_control=frequency_control,
    ), healed_fields=healed or None)


@mcp.tool()
async def meta_reserve_rf_prediction(
    account_id: str,
    rf_prediction_id: str,
) -> dict:
    """
    Book (reserve) a Reach & Frequency prediction — locks the fixed-price buy.

    A prediction at status=1 is only an unreserved forecast. This POSTs
    action=reserve, which RETURNS A NEW reservation id; that reserved id is what
    the ad set's rf_prediction_id must reference. Call this BEFORE creating the
    ad set — attaching the raw (unreserved) quote id to an ad set triggers
    Meta's "review and reserve your ad set before publishing your campaign".

    Args:
        account_id: Meta Ads account ID (act_XXXXXXXXX)
        rf_prediction_id: The status=1 quote prediction id to book.

    Returns:
        {success, data: {id}} — the new reserved prediction id (poll-confirmed).
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_account_id(account_id):
        return _err(err)
    if not rf_prediction_id:
        return _err("rf_prediction_id is required", "MISSING_PREDICTION_ID")
    logger.info(
        "meta_reserve_rf_prediction account=%s rf_prediction_id=%s",
        account_id, rf_prediction_id,
    )
    return _wrap(await meta._reserve_rf_prediction(token, account_id, rf_prediction_id))


@mcp.tool()
async def meta_update_campaign(
    campaign_id: str,
    name: str | None = None,
    status: str | None = None,
    objective: str | None = None,
    special_ad_categories: list | None = None,
    daily_budget: int | None = None,
    lifetime_budget: int | None = None,
    bid_strategy: str | None = None,
    start_time: str | None = None,
    end_time: str | None = None,
) -> dict:
    """
    Args:
        campaign_id: Meta Ads campaign ID
        name : New campaign name
        status: ACTIVE | PAUSED | DELETED | ARCHIVED
        objective: OUTCOME_AWARENESS | OUTCOME_TRAFFIC | OUTCOME_ENGAGEMENT |
                   OUTCOME_LEADS | OUTCOME_SALES | OUTCOME_APP_PROMOTION
        special_ad_categories: e.g. ['CREDIT', 'EMPLOYMENT', 'HOUSING'] or []
        daily_budget: Daily budget in cents (e.g. 10000 = $100.00)
        lifetime_budget: Lifetime budget in cents
        bid_strategy: LOWEST_COST_WITHOUT_CAP | LOWEST_COST_WITH_BID_CAP |
                      COST_CAP | LOWEST_COST_WITH_MIN_ROAS
        start_time: ISO 8601 datetime string (e.g. 2024-01-01T00:00:00+0000)
        end_time: ISO 8601 datetime string
    """
    token = _meta_token()
    if not token:
        return {"error": _NO_META}
    return await meta.update_campaign(
        token,
        campaign_id,
        name=name,
        status=status,
        objective=objective,
        special_ad_categories=special_ad_categories,
        daily_budget=daily_budget,
        lifetime_budget=lifetime_budget,
        bid_strategy=bid_strategy,
        start_time=start_time,
        end_time=end_time,
    )


@mcp.tool()
async def meta_get_adsets(
    limit: int = 100,
    account_id: str | None = None,
    campaign_id: str | None = None,
    after: str | None = None,
    name_filter: str | None = None,
    max_results: int | None = None,
    status_filter: str = "",
) -> dict:
    """
    List ad sets for an account or campaign. When campaign_id is given it wins (the
    campaign's edge is read, like meta_get_ads); account_id alone lists the account.

    Returns the COMPLETE set by default — the server follows Meta's pagination
    to the end and merges every page: {data:[...], total_fetched, truncated}.
    `limit` is only the per-request page size. Pass `max_results` ONLY when the
    user asked for a specific number ("show 5 campaigns"): the fetch then stops
    at that many rows and `truncated`/`has_more` is true if more exist.
    Otherwise `truncated` is true only if a later page failed (`partial`).

    To find an ad set by name, pass name_filter — server-side match (exact first, then CONTAIN
    substring) so you resolve a name → id without listing every ad set.

    Args:
        account_id: Meta Ads account ID — provide this OR campaign_id
        campaign_id: Meta Ads campaign ID — provide this OR account_id
        limit: Ad sets per request (page size), 1–200. Normally omit — it does NOT cap the total; use max_results for that.
        after: Optional cursor to start from; pages are still followed to the end. Normally omit.
        name_filter: Optional ad set name to resolve (exact match first, then substring).
        status_filter: Optional — ACTIVE, PAUSED, DELETED, ARCHIVED (filters effective_status on Meta; '' = all).

    Returns:
        {success, data: {data: [{id, name, status, daily_budget, ...}], total_fetched, truncated}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if not account_id and not campaign_id:
        return _err("Provide either account_id or campaign_id")
    if account_id and (err := _check_account_id(account_id)):
        return _err(err)
    if campaign_id and (err := _check_numeric_id("campaign_id", campaign_id)):
        return _err(err)
    if limit < 1 or limit > 200:
        return _err("limit must be between 1 and 200", "INVALID_LIMIT")
    logger.info("meta_get_adsets account_id=%s campaign_id=%s limit=%d after=%s name_filter=%s max_results=%s", account_id, campaign_id, limit, after, name_filter, max_results)
    if err := _check_max_results(max_results):
        return _err(err, "INVALID_MAX_RESULTS")
    if status_filter and (err := _check_enum("status_filter", status_filter, _VALID_STATUS_FILTERS - {""})):
        return _err(err)
    return _wrap(_full_list(await meta.get_adsets(token, account_id=account_id, campaign_id=campaign_id, limit=limit, after=after, name_filter=name_filter, max_rows=max_results, status_filter=status_filter or None)))


@mcp.tool()
async def meta_get_adset_details(adset_id: str) -> dict:
    """
    Get full details for a single ad set.

    Args:
        adset_id: Meta Ads ad set ID (numeric string)

    Returns:
        {success, data: {id, name, status, targeting, optimization_goal, ...}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_numeric_id("adset_id", adset_id):
        return _err(err)
    logger.info("meta_get_adset_details adset_id=%s", adset_id)
    return _wrap(await meta.get_adset_details(token, adset_id))


@mcp.tool()
async def meta_get_rf_prediction_details(rf_prediction_id: str) -> dict:
    """
    Get the details of an existing Reach & Frequency prediction/reservation.

    Used to attach a reservation id created in a previous session or in Meta Ads
    Manager: returns the reserved targeting + flight + destination so the ad set
    can be built to match, plus reservation_status (0 = unreserved quote,
    non-zero = already booked).

    Args:
        rf_prediction_id: Meta reach & frequency prediction ID (numeric string)

    Returns:
        {success, data: {id, status, reservation_status, target_spec,
         start_time, stop_time, destination_ids, ...}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_numeric_id("rf_prediction_id", rf_prediction_id):
        return _err(err)
    logger.info("meta_get_rf_prediction_details rf_prediction_id=%s", rf_prediction_id)
    return _wrap(await meta.get_rf_prediction_details(token, rf_prediction_id))


@mcp.tool()
async def meta_get_adsets_budget(adset_ids: list[str]) -> dict:
    """
    Get budget type and value for one or multiple Meta Ads ad sets in a single API call.
    Returns budget_type (daily | lifetime | unknown) and budget_value in paise for each ad set.

    Args:
        adset_ids: List of one or more Meta Ads ad set IDs
    """
    token = _meta_token()
    if not token:
        return {"error": _NO_META}
    return await meta.get_adsets_budget(token, adset_ids)


@mcp.tool()
async def meta_bulk_get_adset_details(adset_ids: list) -> dict:
    """
    Get full details for multiple ad sets in one call.

    Args:
        adset_ids: List of Meta Ads ad set IDs (numeric strings).
                   Use meta_get_adsets to look up IDs.

    Returns:
        {adset_id: {id, name, status, targeting, optimization_goal, bid_strategy, ...}, ...}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if not adset_ids:
        return _err("adset_ids is required and must not be empty")
    invalid = [aid for aid in adset_ids if not str(aid).strip().isdigit()]
    if invalid:
        return _err(
            f"Invalid adset_id(s): {invalid} — must be numeric strings. "
            "Use meta_get_adsets to look up the correct IDs."
        )
    logger.info("meta_bulk_get_adset_details count=%d", len(adset_ids))
    return await meta.bulk_get_adset_details(token, adset_ids)


def _enforce_sac_min_radius(
    targeting: dict | None,
    special_ad_categories: list | None,
    *,
    caller: str,
) -> None:
    """Special Ad Categories require a >=17 km / 11 mi radius on every CITY entry.

    Mutates ``targeting`` in place. Applied before the API call so a payload that
    Meta would reject ("The location radius you selected is unavailable when
    running ads in this Special Ad Category ... at least 17 kilometers",
    subcode 2909052) is corrected instead.

    Shared by meta_create_adset AND meta_update_adset: Meta enforces the rule on
    any targeting write, so an edit that only changes the location used to fail
    with 2909052 even though the identical shape succeeded at create time.

    Only ``cities`` carries this rule. Region and country entries are left alone
    deliberately — a region takes no radius at all (verified live 2026-07-31: a
    HOUSING ad set targeting geo_locations.regions with no radius was accepted).
    Known gap: ``custom_locations`` (dropped pin / address) is NOT handled here;
    Meta's error text names it, but the geo resolver cannot emit that shape today
    and the km/mi minimum for it has not been live-verified.
    """
    sac = [
        c for c in (special_ad_categories or [])
        if str(c).upper() not in ("", "NONE")
    ]
    if not sac or not isinstance(targeting, dict):
        return
    cities = (targeting.get("geo_locations") or {}).get("cities") or []
    if not cities:
        return
    for city in cities:
        if not isinstance(city, dict):
            continue
        unit = str(city.get("distance_unit") or "kilometer").lower()
        minimum = 11 if unit == "mile" else 17
        if "radius" not in city or (city.get("radius") or 0) < minimum:
            city["radius"] = minimum
            city["distance_unit"] = unit if "distance_unit" in city else "kilometer"
    logger.info(
        "%s: special_ad_categories=%s — enforced min radius on %d city/cities",
        caller, sac, len(cities),
    )


def _coerce_schedule(adset_schedule, pacing_type):
    """Shared by create and update: parse adset_schedule, default pacing_type.

    Meta silently ignores a schedule unless pacing_type is ["day_parting"], so a
    caller that sends only the schedule gets the pacing filled in.
    Returns (adset_schedule, pacing_type, error).
    """
    schedule, err = validators.coerce_adset_schedule(adset_schedule)
    if err:
        return None, None, err
    if isinstance(pacing_type, str):
        try:
            pacing_type = json.loads(pacing_type)
        except json.JSONDecodeError:
            pacing_type = [pacing_type]
    if schedule and not pacing_type:
        pacing_type = ["day_parting"]
    return schedule, pacing_type or None, None


@mcp.tool()
async def meta_create_adset(
    account_id: str,
    campaign_id: str,
    name: str,
    optimization_goal: str,
    billing_event: str | None = None,
    targeting: dict | str | None = None,
    status: str = "PAUSED",
    daily_budget: str | None = None,
    lifetime_budget: str | None = None,
    bid_strategy: str | None = None,
    bid_amount: int | None = None,
    bid_constraints: dict | str | None = None,
    promoted_object: dict | str | None = None,
    ad_set_goal: dict | str | None = None,
    frequency_control_specs: list | str | None = None,
    start_time: str | None = None,
    end_time: str | None = None,
    rf_prediction_id: str | None = None,
    destination_type: str | None = None,
    rf_reach: int | None = None,
    rf_budget: int | None = None,
    rf_frequency_cap: int | None = None,
    is_dynamic_creative: bool | None = None,
    is_incremental_attribution_enabled: bool | None = None,
    attribution_spec: list | str | None = None,
    saved_audience_id: str | None = None,
    adset_schedule: list | str | None = None,
    pacing_type: list | str | None = None,
) -> dict:
    """
    Create a new Meta Ads ad set within a campaign.

    Required args:
        account_id: Meta Ads account ID (format: act_XXXXXXXXX)
        campaign_id: Campaign this ad set belongs to (numeric string)
        name: Ad set name (non-empty)
        targeting: Targeting spec dict — e.g. {"geo_locations": {"countries": ["IN"]}, "age_min": 18}
        optimization_goal: LINK_CLICKS | IMPRESSIONS | REACH | LANDING_PAGE_VIEWS |
                           VIDEO_VIEWS | APP_INSTALLS | CONVERSIONS | LEAD_GENERATION | etc.
        billing_event: IMPRESSIONS | LINK_CLICKS | THRUPLAY (required when optimization_goal is THRUPLAY; video creative mandatory)

    Optional args:
        saved_audience_id: A Saved Audience id. REPLACES `targeting` entirely —
                      a Saved Audience IS a targeting spec, not a list of people
                      like a Custom Audience, so it cannot be merged with one.
                      Anything passed in `targeting` is discarded. Read one first
                      with meta_get_saved_audience; list them with
                      meta_list_saved_audiences.
        status: ACTIVE | PAUSED (default: PAUSED)
        daily_budget: Daily budget in account currency subunits as string (e.g. '50000' = ₹500)
                      Mutually exclusive with lifetime_budget
        lifetime_budget: Lifetime budget in subunits as string — requires end_time
        bid_strategy: LOWEST_COST_WITHOUT_CAP | LOWEST_COST_WITH_BID_CAP | COST_CAP |
                      LOWEST_COST_WITH_MIN_ROAS
        bid_amount: Required for BID_CAP and COST_CAP strategies (value in subunits)
        bid_constraints: Required for MIN_ROAS — e.g. {"roas_average_floor": 20000}
        frequency_control_specs: AUCTION frequency cap, e.g.
            [{"event": "IMPRESSIONS", "interval_days": 7, "max_frequency": 2, "type": "CAP"}].
            Meta allows it only with optimization_goal REACH, under an Awareness or
            Engagement objective. type: CAP (hard max) or TARGET (average).
        promoted_object: Required for certain objectives:
            App promotion: {"application_id": "...", "object_store_url": "..."}
            Pixel/conversion: {"pixel_id": "...", "custom_event_type": "PURCHASE"}
            Page engagement: {"page_id": "<numeric_id>"}
            Also accepts a JSON string, or a BARE id ("639847262548270") when
            optimization_goal implies a single key — LEAD_GENERATION and the
            page-engagement goals mean page_id, OFFSITE_CONVERSIONS/VALUE mean
            pixel_id. Goals needing two fields or offering a choice must send
            the object.
        start_time: ISO 8601 datetime string. With no offset it is read as the AD
                    ACCOUNT's wall clock — the time Ads Manager displays — and
                    stamped before sending, so '2026-01-15T10:00:00' on an IST
                    account schedules 10:00 IST, not 15:30. Pass an explicit offset
                    ('2026-01-15T10:00:00+05:30') to override.
        end_time: ISO 8601 datetime string — required when using lifetime_budget
        rf_prediction_id: Reach & Frequency prediction ID. Required for ad sets under a
                          RESERVED (Reach & Frequency) campaign. When set, the budget lives
                          in the prediction — do not pass daily_budget/lifetime_budget.
        destination_type: Conversion location for Engagement/Traffic objectives.
            Messaging: MESSENGER | WHATSAPP | INSTAGRAM_DIRECT |
                       MESSAGING_INSTAGRAM_DIRECT_MESSENGER | MESSAGING_MESSENGER_WHATSAPP |
                       MESSAGING_INSTAGRAM_DIRECT_WHATSAPP | MESSAGING_INSTAGRAM_DIRECT_MESSENGER_WHATSAPP
            On-content: ON_POST | ON_EVENT | ON_VIDEO | ON_PAGE
            Other: WEBSITE | APP | PHONE_CALL | INSTAGRAM_PROFILE
        attribution_spec: Ads Manager's "Attribution setting" — a list of
            {"event_type": CLICK_THROUGH|VIEW_THROUGH|ENGAGED_VIDEO_VIEW,
             "window_days": 1|7}. CLICK_THROUGH takes 1 or 7; the other two take
            1 only, and Meta rejects a spec with no CLICK_THROUGH row.
            e.g. [{"event_type":"CLICK_THROUGH","window_days":7},
                  {"event_type":"VIEW_THROUGH","window_days":1}]
        is_incremental_attribution_enabled: Ads Manager's "Attribution model" —
            omit or false for Standard, true for Incremental. Eligibility is per
            account, objective and performance goal; Meta rejects the ad set in
            its own words when it does not apply, so this is not pre-validated.
        adset_schedule: Ad scheduling (dayparting) — run only in these time blocks.
            A list of {"start_minute", "end_minute", "days"}: minutes from midnight
            (0-1440) in the ad account's timezone, days 0-6 with 0 = Sunday.
            e.g. [{"start_minute": 540, "end_minute": 1080, "days": [1,2,3,4,5]}]
            = Mon-Fri 09:00-18:00. Meta allows it only with a lifetime budget.
            Optional per block: "timezone_type": "ADVERTISER" (ad account's
            time zone, the default) or "USER" (viewer's time zone).
            Also accepts a JSON string.
        pacing_type: Defaults to ["day_parting"] when adset_schedule is given —
            Meta ignores a schedule without it.

    Returns:
        {success, data: {id: "<adset_id>"}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")

    # ── Step 1: Normalize inputs (self-heal predictable mistakes) ──────────
    normalized, healed = healing.normalize_inputs(
        account_id=account_id,
        status=status,
        optimization_goal=optimization_goal,
        billing_event=billing_event,
        bid_strategy=bid_strategy,
        name=name,
        targeting=targeting,
        daily_budget=daily_budget,
        lifetime_budget=lifetime_budget,
    )
    account_id        = normalized.get("account_id", account_id)
    status            = normalized.get("status", status)
    optimization_goal = normalized.get("optimization_goal", optimization_goal)
    billing_event     = normalized.get("billing_event", billing_event)
    bid_strategy      = normalized.get("bid_strategy", bid_strategy)
    name              = normalized.get("name", name)
    targeting         = normalized.get("targeting", targeting)
    daily_budget      = normalized.get("daily_budget", daily_budget)
    lifetime_budget   = normalized.get("lifetime_budget", lifetime_budget)

    # billing_event is omitted only for RESERVED (Reach & Frequency) ad sets,
    # which always bill on impressions — the same value the RESERVED branch below
    # forces anyway. AUCTION always supplies it from the rulebook, so this default
    # never triggers there. Setting it here (before the enum check) lets a RESERVED
    # ad set through the required-field validation without changing AUCTION.
    if billing_event is None:
        billing_event = "IMPRESSIONS"

    # Log the intended ad-set payload BEFORE any validation, so it's always
    # visible even when a validator (e.g. objective↔goal compat) rejects the
    # request before it reaches the Graph POST (_post only logs on the wire).
    logger.info(
        "meta_create_adset payload account=%s campaign=%s name=%s goal=%s billing=%s "
        "status=%s daily_budget=%s lifetime_budget=%s bid_strategy=%s bid_amount=%s "
        "targeting=%s promoted_object=%s",
        account_id, campaign_id, name, optimization_goal, billing_event, status,
        daily_budget, lifetime_budget, bid_strategy, bid_amount, targeting, promoted_object,
    )

    # ── Step 1b: Normalise the object-shaped arguments ────────────────────
    # Before any validation, because every rule below reads these as dicts. A
    # bare id is resolved to its key from optimization_goal — see
    # validators.coerce_promoted_object.
    promoted_object, promo_coerce_err = validators.coerce_promoted_object(
        optimization_goal, promoted_object,
    )
    if promo_coerce_err:
        return _err(promo_coerce_err, "INVALID_PROMOTED_OBJECT")
    targeting, targeting_coerce_err = validators.coerce_dict_arg("targeting", targeting)
    if targeting_coerce_err:
        return _err(targeting_coerce_err, "INVALID_TARGETING")
    frequency_control_specs = _as_list(frequency_control_specs)
    if frequency_control_specs:
        fc_errors = validators.validate_frequency_control_specs(frequency_control_specs)
        if fc_errors:
            return _err(f"frequency_control_specs invalid: {'; '.join(fc_errors)}",
                        "INVALID_FREQ_CONTROL")

    ad_set_goal, goal_coerce_err = validators.coerce_dict_arg(
        "ad_set_goal", ad_set_goal,
    )
    if goal_coerce_err:
        return _err(goal_coerce_err, "INVALID_AD_SET_GOAL")
    bid_constraints, bid_coerce_err = validators.coerce_dict_arg(
        "bid_constraints", bid_constraints,
    )
    if bid_coerce_err:
        return _err(bid_coerce_err)
    adset_schedule, pacing_type, schedule_err = _coerce_schedule(adset_schedule, pacing_type)
    if schedule_err:
        return _err(schedule_err, "INVALID_ADSET_SCHEDULE")

    # ── Step 2: Core field validation ──────────────────────────────────────
    if err := _check_account_id(account_id):
        return _err(err)
    if err := _check_numeric_id("campaign_id", campaign_id):
        return _err(err)
    if not name:
        return _err("name is required and cannot be empty")
    if not targeting or not isinstance(targeting, dict):
        return _err("targeting must be a non-empty dict", "INVALID_TARGETING")
    if err := _check_enum("optimization_goal", optimization_goal, _VALID_OPTIMIZATION_GOALS):
        return _err(err)
    if err := _check_enum("billing_event", billing_event, _VALID_BILLING_EVENTS):
        return _err(err)
    if err := _check_enum("status", status, _VALID_ADSET_STATUSES):
        return _err(err)
    if destination_type and (err := _check_enum("destination_type", destination_type, _VALID_DESTINATION_TYPES)):
        return _err(err)

    # ── Step 3: Budget validation (CBO-aware) ─────────────────────────────
    if daily_budget is not None and lifetime_budget is not None:
        return _err("Provide either daily_budget or lifetime_budget, not both", "MUTUALLY_EXCLUSIVE")
    if daily_budget is not None and not str(daily_budget).isdigit():
        return _err(f"daily_budget '{daily_budget}' must be a numeric string (subunits)", "INVALID_BUDGET")
    if lifetime_budget is not None and not str(lifetime_budget).isdigit():
        return _err(f"lifetime_budget '{lifetime_budget}' must be a numeric string (subunits)", "INVALID_BUDGET")
    if lifetime_budget is not None and not end_time:
        return _err("end_time is required when using lifetime_budget", "MISSING_END_TIME")

    # Check if the parent campaign uses Campaign Budget Optimization (CBO).
    # CBO = campaign has its own daily_budget or lifetime_budget set.
    # If CBO is active:  ad set must NOT have a budget.
    # If CBO is off:     ad set MUST have a budget.
    campaign_info = await meta.get_campaign_details(token, campaign_id)
    campaign_is_cbo = False
    if not campaign_info.get("error"):
        campaign_is_cbo = bool(
            campaign_info.get("daily_budget") or
            campaign_info.get("lifetime_budget")
        )
        # Validate campaign objective ↔ optimization_goal compatibility
        campaign_objective = campaign_info.get("objective", "")
        if obj_err := validators.validate_objective_goal_compat(campaign_objective, optimization_goal):
            return _err(obj_err, "OBJECTIVE_GOAL_INCOMPATIBLE")
        # Validate campaign objective-level promoted_object requirements (e.g. APP_PROMOTION always needs app)
        if camp_promo_err := validators.validate_campaign_promoted_object(campaign_objective, promoted_object):
            return _err(camp_promo_err, "INVALID_PROMOTED_OBJECT")

        # Special Ad Categories require a minimum geo radius on every city entry
        # (see _enforce_sac_min_radius — shared with meta_update_adset).
        _enforce_sac_min_radius(
            targeting,
            campaign_info.get("special_ad_categories"),
            caller="meta_create_adset",
        )

    # Reach & Frequency (RESERVED): a RESERVED ad set needs a prediction id that
    # holds the reserved audience/budget. If the parent campaign is RESERVED and
    # the caller didn't already supply one (e.g. via meta_create_rf_prediction +
    # meta_reserve_rf_prediction run separately), build it here from the
    # campaign's flight window + the reach/budget/frequency the caller gave, then
    # attach its id. Purely additive and gated: for AUCTION (the Meta default) or
    # any call without rf_reach/rf_budget this block is skipped entirely, so it
    # never changes existing behaviour — including the manual
    # meta_create_rf_prediction -> meta_reserve_rf_prediction -> meta_create_adset
    # path, which still works unchanged by passing rf_prediction_id directly.
    if (not rf_prediction_id
            and (campaign_info.get("buying_type") or "").upper() == "RESERVED"
            and (rf_reach is not None or rf_budget is not None)):
        # A naive timestamp is the AD ACCOUNT's wall clock, not the container's.
        # .timestamp() on a naive datetime resolves in the process timezone (UTC in
        # Docker), which shifted every IST flight window +5:30 and pushed the
        # prediction into status=12 (unpriceable) — verified live 2026-08-28:
        # 10 Sep 11:00->17 Sep 20:00 prices, the same window +5:30 does not.
        _acct = await meta.get_account_info(token, account_id)
        _acct_tz = (_acct or {}).get("timezone_name") or "UTC"

        def _epoch(v):
            try:
                from datetime import datetime
                from zoneinfo import ZoneInfo
                dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=ZoneInfo(_acct_tz))
                return int(dt.timestamp())
            except Exception:
                return None
        # The flight window comes from the ad set's own start_time/end_time (the
        # rulebook carries the campaign's dates into these), NOT from a campaign
        # read-back: Meta does not persist start_time/stop_time on a RESERVED
        # campaign object, so re-reading it returns 1970/None.
        rf_start = _epoch(start_time)
        rf_stop = _epoch(end_time)
        logger.info(
            "RF prediction inputs: adset start_time=%r end_time=%r -> epoch start=%r stop=%r",
            start_time, end_time, rf_start, rf_stop,
        )
        if rf_start is None or rf_stop is None:
            return _err(
                "This Reach & Frequency ad set is missing a valid start/end flight "
                "window. Re-create the campaign with both a start and end date.",
                "RF_MISSING_FLIGHT",
            )
        # Do NOT strip targeting_automation/advantage_audience here — tested live
        # and confirmed it breaks the prediction computation itself (Meta returns
        # status=12 with every metric zeroed, i.e. it can't compute a curve at all
        # without it). Keep the targeting exactly as built for the ad set; the
        # Advantage+ "can't be changed" conflict (if any) is handled after the
        # prediction succeeds, below. frequency_control is left at
        # meta.create_rf_prediction's own default ("cap") — confirmed working live
        # for reach-mode requests on this account before an unrelated account
        # spend-cap limit was hit; do not change without new live evidence.
        pred = await meta.create_rf_prediction(
            token, account_id,
            objective=campaign_info.get("objective", ""),
            start_time=rf_start,
            stop_time=rf_stop,
            target_spec=targeting or {},
            frequency_cap=rf_frequency_cap or 1,
            reach=rf_reach,
            budget=rf_budget,
            # The ad set's optimization goal tells the prediction whether this is
            # a VIDEO buy (THRUPLAY / *_VIDEO_VIEWS). Without it, a video-goal
            # Awareness reservation is priced as plain REACH and Meta later
            # rejects the video ad ("you didn't select that your ad format would
            # include video"). Was previously not forwarded.
            optimization_goal=optimization_goal,
            buying_type="RESERVED",
            campaign_group_id=campaign_id,
        )
        if pred.get("error"):
            return _wrap(pred)
        if not pred.get("id") or str(pred.get("status")) != "1":
            return _err(
                "The Reach & Frequency reservation isn't ready yet — please try again in a moment.",
                "RF_PREDICTION_PENDING",
            )
        quote_id = pred["id"]
        # A status=1 prediction is only an UNRESERVED forecast. Attaching the quote
        # id straight to the ad set makes Meta reject it ("review and reserve your
        # ad set before publishing"). So book it: POST action=reserve, which returns
        # a NEW reserved id — that reserved id is what the ad set must reference.
        reserved = await meta._reserve_rf_prediction(token, account_id, quote_id)
        if reserved.get("error"):
            return _wrap(reserved)
        rf_prediction_id = reserved.get("id") or quote_id
        # Match the ad set to exactly what Meta reserved: the enriched targeting
        # the prediction was computed against. start_time/end_time already hold the
        # flight (carried from the campaign by the rulebook) — do NOT fall back to
        # the campaign read-back, which returns 1970/None for RESERVED.
        targeting = pred.get("target_spec") or targeting
        # A RESERVED campaign already uses Advantage+ audience (the reserved
        # prediction defines the audience), so the ad set may NOT also send
        # targeting_automation / advantage_audience — Meta rejects it as trying to
        # change a locked control ("...can't be changed because your campaign uses
        # Advantage+ audience"). Strip it for RESERVED ad sets only.
        if isinstance(targeting, dict):
            targeting = {k: v for k, v in targeting.items() if k != "targeting_automation"}

    if rf_prediction_id:
        # Reach & Frequency (RESERVED) ad set — the budget is held by the
        # prediction, never on the ad set itself. Skip the CBO/ABO budget gate.
        # R&F always bills on impressions regardless of optimization goal.
        billing_event = "IMPRESSIONS"
        # promoted_object is not valid for RESERVED ad sets (budget/targeting live
        # in the prediction). Strip it regardless of what the caller passed.
        promoted_object = None
        # ENGAGEMENT ThruPlay reservation: Meta needs destination_type=ON_VIDEO
        # on the ad set (engagement's only reserved goal, ON_VIDEO is its only
        # valid destination — matrix valid_destinations_by_goal[THRUPLAY]=
        # [ON_VIDEO], and the live-verified reservation-engagement-thruplay
        # chain used it). Without it the AD is rejected at attach with "Your
        # campaign must include an ad set with a selected object to promote..."
        # (code 100/1885154).
        #
        # SCOPED TO ENGAGEMENT ONLY. Awareness also has a THRUPLAY goal, but its
        # valid destinations are WEBSITE/UNDEFINED/MESSENGER — ON_VIDEO is
        # REJECTED ("Selected destination type is not supported for this
        # objective"). A video AWARENESS buy stays destination-less (UNDEFINED)
        # and declares video through the PREDICTION objective (VIDEO_VIEWS, set
        # in create_rf_prediction) instead — NOT through destination_type.
        _rf_objective = (campaign_info.get("objective") or "").upper()
        if _rf_objective == "OUTCOME_ENGAGEMENT" and (optimization_goal or "").upper() == "THRUPLAY":
            destination_type = "ON_VIDEO"
    elif campaign_is_cbo:
        # Reject if caller explicitly passed a budget — Meta rejects ad-set budgets for CBO
        if daily_budget is not None or lifetime_budget is not None:
            return _err(
                "Budget is already set at campaign level (CBO) — remove daily_budget and lifetime_budget from ad set",
                "CBO_CAMPAIGN_NO_ADSET_BUDGET",
            )
    else:
        if daily_budget is None and lifetime_budget is None:
            return _err(
                "This ad set needs a budget — add a Daily budget or Lifetime budget.",
                "MISSING_BUDGET",
            )

    # ── Step 4: Bid strategy ↔ amount/constraints (schema validator) ───────
    bid_errors = validators.validate_bid_strategy_constraints(bid_strategy, bid_amount, bid_constraints)
    if bid_errors:
        return _err(bid_errors[0], "BID_STRATEGY_CONSTRAINT")

    # ── Step 5: optimization_goal ↔ billing_event compatibility ───────────
    # Skip for RESERVED (R&F) — Meta's R&F billing rules differ from auction;
    # IMPRESSIONS is always valid for R&F regardless of optimization_goal.
    if not rf_prediction_id:
        if compat_err := validators.validate_goal_billing_compat(optimization_goal, billing_event):
            return _err(compat_err, "GOAL_BILLING_INCOMPATIBLE")

    # ── Step 6: Targeting spec deep validation ─────────────────────────────
    targeting_errors = validators.validate_targeting(targeting)
    if targeting_errors:
        return _err(
            f"Targeting validation failed: {'; '.join(targeting_errors)}",
            "INVALID_TARGETING",
        )

    # ── Step 7: promoted_object requirements ──────────────────────────────
    # Prune BEFORE validating, so what is checked is what actually gets sent.
    promoted_object, _pruned = validators.prune_promoted_object(
        optimization_goal, promoted_object)
    if _pruned:
        logger.info("meta_create_adset: pruned promoted_object keys %s (goal=%s)",
                    ", ".join(_pruned), optimization_goal)
    if promo_err := validators.validate_promoted_object(
            optimization_goal, promoted_object, destination_type):
        return _err(promo_err, "INVALID_PROMOTED_OBJECT")

    # ── Step 8: Datetime format ────────────────────────────────────────────
    if start_time and (err := _check_iso8601("start_time", start_time)):
        return _err(err)
    if end_time and (err := _check_iso8601("end_time", end_time)):
        return _err(err)

    logger.info(
        "meta_create_adset account=%s campaign=%s name=%s goal=%s billing=%s strategy=%s healed=%s",
        account_id, campaign_id, name, optimization_goal, billing_event, bid_strategy, healed,
    )
    result = _wrap(await meta.create_adset(
        token,
        account_id,
        campaign_id=campaign_id,
        name=name,
        targeting=targeting,
        optimization_goal=optimization_goal,
        billing_event=billing_event,
        status=status,
        daily_budget=daily_budget,
        lifetime_budget=lifetime_budget,
        bid_amount=bid_amount,
        bid_strategy=bid_strategy,
        bid_constraints=bid_constraints,
        promoted_object=promoted_object,
        ad_set_goal=ad_set_goal,
        frequency_control_specs=frequency_control_specs,
        start_time=start_time,
        end_time=end_time,
        rf_prediction_id=rf_prediction_id,
        destination_type=destination_type,
        is_dynamic_creative=is_dynamic_creative,
        is_incremental_attribution_enabled=is_incremental_attribution_enabled,
        attribution_spec=attribution_spec,
        saved_audience_id=saved_audience_id,
        adset_schedule=adset_schedule,
        pacing_type=pacing_type,
    ), healed_fields=healed or None)
    if result.get("success") and optimization_goal.upper() in ("THRUPLAY", "VIDEO_VIEWS"):
        result["warning"] = (
            f"{optimization_goal.upper()} adsets require a video creative. "
            "Image creatives will be rejected by Meta when creating the ad. "
            "Use meta_create_ad_creative with the video_id parameter."
        )
    return result


@mcp.tool()
async def meta_update_adset(
    adset_id: str,
    name: str | None = None,
    status: str | None = None,
    daily_budget: str | None = None,
    lifetime_budget: str | None = None,
    bid_strategy: str | None = None,
    bid_amount: int | None = None,
    # Widened for the same reason as meta_create_adset: pydantic rejects a JSON
    # string at the signature, before any handler here can explain why.
    bid_constraints: dict | str | None = None,
    targeting: dict | str | None = None,
    frequency_control_specs: list | str | None = None,
    promoted_object: dict | str | None = None,
    adset_schedule: list | str | None = None,
    pacing_type: list | str | None = None,
) -> dict:
    """
    Update settings on an existing ad set. At least one field must be provided.

    Args:
        adset_id: Meta Ads ad set ID (numeric string)
        name: New ad set name
        status: ACTIVE | PAUSED | DELETED | ARCHIVED
        daily_budget: Daily budget in account currency subunits as string (e.g. '50000' = ₹500).
                      Mutually exclusive with lifetime_budget.
        lifetime_budget: Lifetime budget in subunits as string. Mutually exclusive with daily_budget.
        bid_strategy: LOWEST_COST_WITHOUT_CAP | LOWEST_COST_WITH_BID_CAP | COST_CAP
        bid_amount: New bid/cost cap in account currency subunits
        bid_constraints: e.g. {"roas_average_floor": 20000}
        targeting: Replacement targeting spec dict
        frequency_control_specs: e.g. [{"event": "IMPRESSIONS", "interval_days": 7, "max_frequency": 2}]
        promoted_object: The object this ad set promotes — a dict or a JSON
                         string. e.g. {"page_id": "123456"} for PAGE_LIKES,
                         {"pixel_id": "123", "custom_event_type": "PURCHASE"} for conversions.
        adset_schedule: Replacement ad schedule — same shape as meta_create_adset.
                        pacing_type defaults to ["day_parting"] alongside it.

    Returns:
        {success, data: {success: true, confirmation_link: "..."}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_numeric_id("adset_id", adset_id):
        return _err(err)

    # Normalize enums before validation
    if status:
        status, _ = healing.normalize_enum("status", status)
    if bid_strategy:
        bid_strategy, _ = healing.normalize_enum("bid_strategy", bid_strategy)

    # Object-shaped arguments first, so every rule below reads a dict. Unlike
    # create, there is no optimization_goal here to resolve a BARE id against —
    # the coercer says exactly that rather than guessing a key on an update.
    promoted_object, promo_coerce_err = validators.coerce_promoted_object(
        "", promoted_object,
    )
    if promo_coerce_err:
        return _err(promo_coerce_err, "INVALID_PROMOTED_OBJECT")
    # Read-back-only keys are rejected on update exactly as on create, and an
    # update is the other way a promoted_object read off a live ad set gets sent
    # back. No optimization_goal here, so the page/pixel tie-break sits this one
    # out — the read-only strip and the custom_conversion exclusions do not need it.
    promoted_object, _pruned = validators.prune_promoted_object("", promoted_object)
    if _pruned:
        logger.info("meta_update_adset: pruned promoted_object keys %s",
                    ", ".join(_pruned))
    targeting, targeting_coerce_err = validators.coerce_dict_arg("targeting", targeting)
    if targeting_coerce_err:
        return _err(targeting_coerce_err, "INVALID_TARGETING")
    bid_constraints, bid_coerce_err = validators.coerce_dict_arg(
        "bid_constraints", bid_constraints,
    )
    if bid_coerce_err:
        return _err(bid_coerce_err)
    adset_schedule, pacing_type, schedule_err = _coerce_schedule(adset_schedule, pacing_type)
    if schedule_err:
        return _err(schedule_err, "INVALID_ADSET_SCHEDULE")

    if status and (err := _check_enum("status", status, _VALID_ADSET_STATUSES)):
        return _err(err)
    if bid_strategy and (err := _check_enum("bid_strategy", bid_strategy, _VALID_BID_STRATEGIES)):
        return _err(err)

    if daily_budget is not None and lifetime_budget is not None:
        return _err("Provide either daily_budget or lifetime_budget, not both", "MUTUALLY_EXCLUSIVE")
    if daily_budget is not None and not str(daily_budget).isdigit():
        return _err(f"daily_budget '{daily_budget}' must be a numeric string (subunits)", "INVALID_BUDGET")
    if lifetime_budget is not None and not str(lifetime_budget).isdigit():
        return _err(f"lifetime_budget '{lifetime_budget}' must be a numeric string (subunits)", "INVALID_BUDGET")

    bid_errors = validators.validate_bid_strategy_constraints(bid_strategy, bid_amount, bid_constraints)
    if bid_errors:
        return _err(bid_errors[0], "BID_STRATEGY_CONSTRAINT")

    if bid_amount is not None and (err := _check_positive_int("bid_amount", bid_amount)):
        return _err(err)
    if all(v is None for v in [name, status, daily_budget, lifetime_budget, bid_strategy, bid_amount, bid_constraints, targeting, frequency_control_specs, promoted_object, adset_schedule, pacing_type]):
        return _err("At least one update field must be provided", "NO_UPDATE_FIELDS")

    # Deep-validate targeting if provided
    if targeting:
        targeting, _ = healing.normalize_targeting(targeting)
        t_errors = validators.validate_targeting(targeting)
        if t_errors:
            return _err(f"Targeting validation failed: {'; '.join(t_errors)}", "INVALID_TARGETING")

        # Special Ad Category min-radius applies to UPDATES too — Meta enforces it
        # on any targeting write. Without this, changing only the location on a
        # HOUSING/EMPLOYMENT/etc. ad set failed with #2909052, even though the
        # identical targeting was accepted at create time (where the same rule is
        # applied). Only adset_id is available here, so walk adset -> campaign for
        # the categories, and only pay for those two reads when a city is actually
        # in play (regions/countries carry no radius rule).
        if (targeting.get("geo_locations") or {}).get("cities"):
            _adset_info = await meta.get_adset_details(token, adset_id)
            _camp_id = (
                str((_adset_info or {}).get("campaign_id") or "").strip()
                if not (_adset_info or {}).get("error") else ""
            )
            if _camp_id:
                _camp_info = await meta.get_campaign_details(token, _camp_id)
                if (_camp_info or {}).get("error"):
                    logger.warning(
                        "meta_update_adset: could not read campaign %s for "
                        "special_ad_categories — min-radius NOT enforced: %s",
                        _camp_id, (_camp_info or {}).get("error"),
                    )
                else:
                    _enforce_sac_min_radius(
                        targeting,
                        _camp_info.get("special_ad_categories"),
                        caller="meta_update_adset",
                    )
            else:
                logger.warning(
                    "meta_update_adset: could not resolve campaign_id from adset "
                    "%s — special-ad-category min-radius NOT enforced", adset_id,
                )

    # Validate frequency_control_specs structure
    frequency_control_specs = _as_list(frequency_control_specs)
    if frequency_control_specs:
        fc_errors = validators.validate_frequency_control_specs(frequency_control_specs)
        if fc_errors:
            return _err(f"frequency_control_specs invalid: {'; '.join(fc_errors)}", "INVALID_FREQ_CONTROL")

    logger.info("meta_update_adset adset_id=%s name=%s status=%s daily_budget=%s lifetime_budget=%s bid_strategy=%s", adset_id, name, status, daily_budget, lifetime_budget, bid_strategy)
    return _wrap(await meta.update_adset(
        token,
        adset_id,
        name=name,
        status=status,
        daily_budget=daily_budget,
        lifetime_budget=lifetime_budget,
        bid_strategy=bid_strategy,
        bid_amount=bid_amount,
        bid_constraints=bid_constraints,
        targeting=targeting,
        frequency_control_specs=frequency_control_specs,
        promoted_object=promoted_object,
        adset_schedule=adset_schedule,
        pacing_type=pacing_type,
    ))


@mcp.tool()
async def meta_get_ads(
    account_id: str,
    limit: int = 100,
    campaign_id: str | None = None,
    adset_id: str | None = None,
    after: str | None = None,
    name_filter: str | None = None,
    max_results: int | None = None,
    status_filter: str = "",
) -> dict:
    """
    List ads in an account, optionally filtered by campaign or ad set.

    Returns the COMPLETE set by default — the server follows Meta's pagination
    to the end and merges every page: {data:[...], total_fetched, truncated}.
    `limit` is only the per-request page size. Pass `max_results` ONLY when the
    user asked for a specific number ("show 5 campaigns"): the fetch then stops
    at that many rows and `truncated`/`has_more` is true if more exist.
    Otherwise `truncated` is true only if a later page failed (`partial`).

    To find an ad by name, pass name_filter — server-side match (exact first, then CONTAIN
    substring) so you resolve a name → id without listing every ad.

    Args:
        account_id: Meta Ads account ID (format: act_XXXXXXXXX)
        limit: Ads per request (page size), 1–200. Normally omit — it does NOT cap the total; use max_results for that.
        campaign_id: Optional — filter to only this campaign's ads
        adset_id: Optional — filter to only this ad set's ads
        after: Optional cursor to start from; pages are still followed to the end. Normally omit.
        name_filter: Optional ad name to resolve (exact match first, then substring).
        status_filter: Optional — ACTIVE, PAUSED, DELETED, ARCHIVED (filters effective_status on Meta; '' = all).

    Returns:
        {success, data: {data: [{id, name, status, adset_id, creative, ...}], total_fetched, truncated}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_account_id(account_id):
        return _err(err)
    if limit < 1 or limit > 200:
        return _err("limit must be between 1 and 200", "INVALID_LIMIT")
    if campaign_id and (err := _check_numeric_id("campaign_id", campaign_id)):
        return _err(err)
    if adset_id and (err := _check_numeric_id("adset_id", adset_id)):
        return _err(err)
    logger.info("meta_get_ads account=%s campaign=%s adset=%s limit=%d after=%s name_filter=%s max_results=%s", account_id, campaign_id, adset_id, limit, after, name_filter, max_results)
    if err := _check_max_results(max_results):
        return _err(err, "INVALID_MAX_RESULTS")
    if status_filter and (err := _check_enum("status_filter", status_filter, _VALID_STATUS_FILTERS - {""})):
        return _err(err)
    return _wrap(_full_list(await meta.get_ads(token, account_id, limit=limit, campaign_id=campaign_id, adset_id=adset_id, after=after, name_filter=name_filter, max_rows=max_results, status_filter=status_filter or None)))


@mcp.tool()
async def fetch_meta_qc_details(account_id: str, limit: int = 1000) -> dict:
    """
    Fetch campaigns (ACTIVE, PAUSED, ARCHIVED), ad sets and ads for a Meta Ads
    account in the fewest possible API calls, returned as a nested tree (account →
    campaigns → adsets → ads) with pagination fully handled for you.

    Use this when you need the complete object tree of an account for QC — do NOT
    loop meta_get_campaigns / meta_get_adsets / meta_get_ads yourself. This tool
    uses the account-level edges (not per-campaign loops), follows each level's
    pagination cursor until exhausted, then stitches the levels into a hierarchy.

    Note: Meta API does not support fetching DELETED campaigns; only ACTIVE,
    PAUSED, and ARCHIVED are available.

    Args:
        account_id: Meta Ads account ID (format: act_XXXXXXXXX)
        limit:      Objects per page, 1–1000. Defaults to 1000 to minimise pagination.

    Returns:
        {success, data: {
            account_id, account_name,
            campaigns: [{
                id, name, status, effective_status, objective, account_name,
                adsets: [{
                    id, name, status, effective_status, campaign_id,
                    ads: [{id, name, status, effective_status, adset_id}]
                }]
            }],
            counts: {campaigns, adsets, ads},
            orphan_adsets: [...],   # only if an adset's campaign isn't present
            orphan_ads:    [...]    # only if an ad's adset isn't present
        }}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_account_id(account_id):
        return _err(err)
    if limit < 1 or limit > 1000:
        return _err("limit must be between 1 and 1000", "INVALID_LIMIT")
    logger.info("fetch_meta_qc_details account_id=%s limit=%d", account_id, limit)
    return _wrap(await meta.get_qc_details(token, account_id, limit=limit))




@mcp.tool()
async def meta_get_tree_page(
    account_id: str,
    level: str = "campaign",
    campaign_id: str | None = None,
    adset_id: str | None = None,
    after: str | None = None,
    limit: int = TREE_PAGE_DEFAULT_LIMIT,
    name_filter: str | None = None,
    status_filter: str = "",
    all_pages: bool = False,
) -> dict:
    """
    One page of an account's campaign tree, for pickers that load as the user
    scrolls (campaigns) and as a node is opened (its ad sets, then its ads).
    Light fields only. Use fetch_meta_qc_details when the WHOLE tree is needed.

    Args:
        account_id:  Meta Ads account ID (format: act_XXXXXXXXX)
        level:       'campaign' | 'adset' | 'ad'
        campaign_id: For 'adset' / 'ad' — that campaign's children
        adset_id:    For 'ad' — that ad set's ads
        after:       Cursor from the previous page's next_cursor
        limit:       Rows per page, 1–200
        name_filter: Name substring, or an id when all digits
        status_filter: Campaigns only — comma-separated effective statuses
                     (ACTIVE, PAUSED, DELETED, ARCHIVED, IN_PROCESS, WITH_ISSUES);
                     '' = ACTIVE, PAUSED, ARCHIVED, IN_PROCESS, WITH_ISSUES
        all_pages:   Follow the cursor to the end (for a node's children)

    Returns:
        {success, data: {data: [{id, name, status, effective_status, ...}],
                         next_cursor, total_count}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_account_id(account_id):
        return _err(err)
    if level not in TREE_LEVELS:
        return _err(f"level must be one of {sorted(TREE_LEVELS)}", "INVALID_LEVEL")
    if campaign_id and (err := _check_numeric_id("campaign_id", campaign_id)):
        return _err(err)
    if adset_id and (err := _check_numeric_id("adset_id", adset_id)):
        return _err(err)
    if not 1 <= limit <= TREE_PAGE_MAX_LIMIT:
        return _err(f"limit must be between 1 and {TREE_PAGE_MAX_LIMIT}", "INVALID_LIMIT")
    statuses = [s.strip().upper() for s in (status_filter or "").split(",") if s.strip()]
    if bad := [s for s in statuses if s not in TREE_FILTER_STATUSES]:
        return _err(f"status_filter: unknown {bad}; use {sorted(TREE_FILTER_STATUSES)}", "INVALID_STATUS")
    logger.info("meta_get_tree_page account=%s level=%s campaign=%s adset=%s after=%s limit=%d q=%s statuses=%s all=%s",
                account_id, level, campaign_id, adset_id, bool(after), limit, name_filter, statuses, all_pages)
    return _wrap(await meta.get_tree_page(
        token, account_id, level, campaign_id=campaign_id, adset_id=adset_id,
        after=after, limit=limit, name_filter=name_filter,
        statuses=statuses or None, all_pages=all_pages))


@mcp.tool()
async def meta_create_ad(
    account_id: str,
    name: str,
    adset_id: str,
    creative_id: str,
    status: str = "PAUSED",
    bid_amount: int | None = None,
    tracking_specs: list | None = None,
) -> dict:
    """
    Create a new ad within an ad set.

    Args:
        account_id: Meta Ads account ID (format: act_XXXXXXXXX)
        name: Ad name (non-empty)
        adset_id: Ad set this ad belongs to (numeric string)
        creative_id: ID of an existing creative from meta_create_ad_creative (numeric string)
        status: ACTIVE | PAUSED (default: PAUSED)
        bid_amount: Optional bid override in account currency subunits
        tracking_specs: Optional tracking spec list (advanced)

    Returns:
        {success, data: {id: "<ad_id>"}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_account_id(account_id):
        return _err(err)
    if not name or not name.strip():
        return _err("name is required and cannot be empty")
    if err := _check_numeric_id("adset_id", adset_id):
        return _err(err)
    if err := _check_numeric_id("creative_id", creative_id):
        return _err(err)
    if err := _check_enum("status", status, _VALID_CAMPAIGN_STATUSES):
        return _err(err)
    if bid_amount is not None and (err := _check_positive_int("bid_amount", bid_amount)):
        return _err(err)

    # Pre-flight: check adset optimization_goal → block image creatives for video-only goals
    _VIDEO_REQUIRED_GOALS = frozenset({"VIDEO_VIEWS", "THRUPLAY"})
    adset_info = await meta.get_adset_details(token, adset_id)
    if not adset_info.get("error"):
        adset_goal = adset_info.get("optimization_goal", "")
        if adset_goal in _VIDEO_REQUIRED_GOALS:
            creative_info = await meta.get_creative_details(token, creative_id)
            if not creative_info.get("error"):
                obj_type = creative_info.get("object_type", "")
                # A per-placement video creative is an asset feed, which Meta types
                # SHARE; its videos live in asset_feed_spec, not object_type.
                feed = creative_info.get("asset_feed_spec") or {}
                feed_is_video = bool(feed.get("videos")) or "SINGLE_VIDEO" in (feed.get("ad_formats") or [])
                if obj_type and obj_type != "VIDEO" and not feed_is_video:
                    return _err(
                        f"This ad set uses optimization_goal='{adset_goal}' which requires a video creative. "
                        f"The provided creative (ID: {creative_id}) is type '{obj_type}'. "
                        "Create a video creative using meta_create_ad_creative with the video_id parameter.",
                        "CREATIVE_TYPE_MISMATCH",
                    )

    logger.info("meta_create_ad account=%s adset=%s creative=%s name=%s", account_id, adset_id, creative_id, name)
    return _wrap(await meta.create_ad(
        token,
        account_id,
        name=name,
        adset_id=adset_id,
        creative_id=creative_id,
        status=status,
        bid_amount=bid_amount,
        tracking_specs=tracking_specs,
    ))


@mcp.tool()
async def meta_get_ad_details(ad_id: str) -> dict:
    """
    Get full details for a single ad including creative info.

    Args:
        ad_id: Meta Ads ad ID (numeric string)

    Returns:
        {success, data: {id, name, status, creative, bid_amount, ...}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_numeric_id("ad_id", ad_id):
        return _err(err)
    logger.info("meta_get_ad_details ad_id=%s", ad_id)
    return _wrap(await meta.get_ad_details(token, ad_id))


@mcp.tool()
async def meta_get_custom_audience(audience_id: str) -> dict:
    """
    Get a Custom Audience's status, retention window and approximate size.

    Args:
        audience_id: Meta Custom Audience ID (numeric string). Found under an
                     ad set's targeting.custom_audiences[].id.

    Returns:
        {success, data: {id, name, operation_status, delivery_status,
         retention_days,
         approximate_count_lower_bound, approximate_count_upper_bound,
         permission_for_actions, sharing_status}}

        sharing_status.status is SHARED / IN_PROGRESS / NOT_SHARED for an
        audience another business shared in, and null for one this business
        owns. permission_for_actions covers can_edit / can_share /
        can_see_insight — NOT whether the audience may be targeted.
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_numeric_id("audience_id", audience_id):
        return _err(err)
    logger.info("meta_get_custom_audience audience_id=%s", audience_id)
    return _wrap(await meta.get_custom_audience(token, audience_id))


@mcp.tool()
async def meta_list_saved_audiences(account_id: str, limit: int = 500) -> dict:
    """
    List the SAVED audiences on an ad account.

    A Saved Audience is NOT a Custom Audience and the two cannot be swapped: a
    Custom Audience is a list of people that joins targeting.custom_audiences,
    while a Saved Audience IS a stored targeting spec (geo, age, interests) with
    no slot in targeting. They sit together in Ads Manager and their ids look
    alike, so use this to tell them apart when an id is not in
    meta_list_custom_audiences — "not a Custom Audience" and "does not exist"
    are different answers.

    Args:
        account_id: Meta Ads account ID (format: act_XXXXXXXXX)
        limit:      rows per request while paging (default 500). ALL saved
                    audiences are returned regardless — this is not a cap.

    Returns:
        {success, data: {data: [{id, name, sentence_lines, time_created}]}}

        sentence_lines is Meta's plain-English rendering of the targeting
        ("People who live in Pune, aged 30-58 …").
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_account_id(account_id):
        return _err(err)
    logger.info("meta_list_saved_audiences account_id=%s limit=%s", account_id, limit)
    return _wrap(await meta.list_saved_audiences(token, account_id, limit))


@mcp.tool()
async def meta_get_saved_audience(saved_audience_id: str) -> dict:
    """
    Get one Saved Audience, including the full targeting spec it stores.

    Use this to read a Saved Audience's settings so they can be expressed as the
    sheet's own targeting columns (Locations, Age Min/Max, Genders, Languages,
    Placements) — a saved audience id itself cannot be used in a bulk row.

    Args:
        saved_audience_id: Meta Saved Audience ID (numeric string).

    Returns:
        {success, data: {id, name, sentence_lines, targeting,
         time_created, time_updated}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_numeric_id("saved_audience_id", saved_audience_id):
        return _err(err)
    logger.info("meta_get_saved_audience saved_audience_id=%s", saved_audience_id)
    return _wrap(await meta.get_saved_audience(token, saved_audience_id))


@mcp.tool()
async def meta_list_custom_conversions(account_id: str, limit: int = 200) -> dict:
    """
    List the Custom Conversions defined on an ad account (Events Manager rules).

    Use this to turn a typed conversion-event NAME into the id an ad set needs
    (promoted_object.custom_conversion_id). A name that matches nothing here is
    not a custom conversion — it is either a standard event or a custom PIXEL
    event, which travels as custom_event_type=OTHER plus custom_event_str.

    Args:
        account_id: Meta Ads account ID (format: act_XXXXXXXXX)
        limit:      Max custom conversions to return (default 200).

    Returns:
        {success, data: {data: [{id, name, custom_event_type, rule, description,
         pixel, is_archived, creation_time}]}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_account_id(account_id):
        return _err(err)
    logger.info("meta_list_custom_conversions account_id=%s limit=%s", account_id, limit)
    return _wrap(await meta.list_custom_conversions(token, account_id, limit))


@mcp.tool()
async def meta_list_custom_audiences(account_id: str, limit: int = 500) -> dict:
    """
    List the Custom + Lookalike audiences available on an ad account.

    Use this to turn an audience NAME into the id an ad set's targeting needs
    (targeting.custom_audiences / excluded_custom_audiences). Names are only
    unique within one account, so always pass the account the ad set belongs to.

    Args:
        account_id: Meta Ads account ID (format: act_XXXXXXXXX)
        limit:      Max audiences to return (default 500).

    Returns:
        {success, data: {data: [{id, name, subtype, operation_status,
         delivery_status, retention_days, approximate_count_lower_bound,
         approximate_count_upper_bound, time_updated}]}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_account_id(account_id):
        return _err(err)
    logger.info("meta_list_custom_audiences account_id=%s limit=%s", account_id, limit)
    return _wrap(await meta.list_custom_audiences(token, account_id, limit))


@mcp.tool()
async def meta_get_lead_form(form_id: str) -> dict:
    """
    Get a Lead (Instant) Form's status and privacy policy.

    Args:
        form_id: Meta Lead Gen Form ID (numeric string). Found in a creative's
                 object_story_spec.link_data.lead_gen_form_id (or page-level).

    Returns:
        {success, data: {id, name, status, privacy_policy_url, legal_content,
         follow_up_action_url, page_id, questions}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_numeric_id("form_id", form_id):
        return _err(err)
    logger.info("meta_get_lead_form form_id=%s", form_id)
    return _wrap(await meta.get_lead_form(token, form_id))


@mcp.tool()
async def meta_get_adset_delivery_estimate(adset_id: str) -> dict:
    """
    Get an ad set's estimated audience size (the "Estimated audience size" Meta
    shows in Ads Manager). Works for auction and reservation ad sets.

    Args:
        adset_id: Meta Ads ad set ID (numeric string).

    Returns:
        {success, data: {data: [{estimate_mau_lower_bound,
         estimate_mau_upper_bound, estimate_dau, estimate_ready}]}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_numeric_id("adset_id", adset_id):
        return _err(err)
    logger.info("meta_get_adset_delivery_estimate adset_id=%s", adset_id)
    return _wrap(await meta.get_adset_delivery_estimate(token, adset_id))


@mcp.tool()
async def meta_get_ad_images(account_id: str, hashes: list) -> dict:
    """
    Get image dimensions (width/height) for ad images, looked up by hash.

    Args:
        account_id: Meta Ads account ID (format: act_XXXXXXXXX).
        hashes:     List of image hashes (from a creative's image_hash /
                    object_story_spec / asset_feed_spec).

    Returns:
        {success, data: {data: [{hash, width, height, original_width,
         original_height, url, name, permalink_url}]}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_account_id(account_id):
        return _err(err)
    logger.info("meta_get_ad_images account_id=%s hashes=%d", account_id, len(hashes or []))
    return _wrap(await meta.get_ad_images(token, account_id, hashes))


@mcp.tool()
async def meta_get_video(video_id: str) -> dict:
    """
    Get a video's length (seconds) and format renditions (width/height).

    Args:
        video_id: Meta video ID (numeric string), from a creative's
                  object_story_spec.video_data.video_id / asset_feed_spec.

    Returns:
        {success, data: {id, title, length, format: [{width, height, ...}],
         created_time, status}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_numeric_id("video_id", video_id):
        return _err(err)
    logger.info("meta_get_video video_id=%s", video_id)
    return _wrap(await meta.get_video(token, video_id))


@mcp.tool()
async def meta_bulk_get_video(video_ids: list) -> dict:
    """
    Get length and format renditions for multiple videos in one call.

    Args:
        video_ids: List of Meta video IDs (numeric strings), at most 50 per call.

    Returns:
        {video_id: {id, title, length, format, created_time, status, picture, thumbnails}
         | {error}, ...}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if not video_ids:
        return _err("video_ids is required and must not be empty")
    invalid = [v for v in video_ids if not str(v).strip().isdigit()]
    if invalid:
        return _err(f"Invalid video_id(s): {invalid} — must be numeric strings.")
    if len(video_ids) > 50:
        return _err("At most 50 video_ids per call (one Graph batch).")
    logger.info("meta_bulk_get_video count=%d", len(video_ids))
    return await meta.bulk_get_videos(token, video_ids)


@mcp.tool()
async def meta_bulk_get_ad_details(ad_ids: list) -> dict:
    """
    Get full details for multiple ads including creative info in one call.

    Args:
        ad_ids: List of Meta Ads ad IDs (numeric strings).
                Use meta_get_ads to look up IDs.

    Returns:
        {ad_id: {id, name, status, creative, bid_amount, ...}, ...}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if not ad_ids:
        return _err("ad_ids is required and must not be empty")
    invalid = [aid for aid in ad_ids if not str(aid).strip().isdigit()]
    if invalid:
        return _err(
            f"Invalid ad_id(s): {invalid} — must be numeric strings. "
            "Use meta_get_ads to look up the correct IDs."
        )
    logger.info("meta_bulk_get_ad_details count=%d", len(ad_ids))
    return await meta.bulk_get_ad_details(token, ad_ids)


@mcp.tool()
async def meta_bulk_get_post_content(story_ids: list) -> dict:
    """
    Get the actual content (message, link, image/video) of existing Page
    posts that "boosted post" ads promote — an ad whose creative has an
    effective_object_story_id but no object_story_spec has no other source
    for its message, image or link.

    Args:
        story_ids: List of Meta post ids in "PAGE_ID_POST_ID" form — this is
                   exactly what creative.effective_object_story_id already
                   is on such an ad (from meta_bulk_get_ad_details).

    Returns:
        {story_id: {id, message, permalink_url, attachments}, ...}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if not story_ids:
        return _err("story_ids is required and must not be empty")
    invalid = [s for s in story_ids if "_" not in str(s)]
    if invalid:
        return _err(
            f"Invalid story id(s): {invalid} — expected 'PAGE_ID_POST_ID' form, "
            "the same shape as creative.effective_object_story_id."
        )
    logger.info("meta_bulk_get_post_content count=%d", len(story_ids))
    return await meta.bulk_get_post_content(token, story_ids)


@mcp.tool()
async def meta_update_ad(
    ad_id: str,
    name: str | None = None,
    status: str | None = None,
    bid_amount: int | None = None,
) -> dict:
    """
    Update an ad's name, status or bid. At least one field must be provided.

    Args:
        ad_id: Meta Ads ad ID (numeric string)
        name: New ad name
        status: ACTIVE | PAUSED | DELETED | ARCHIVED
        bid_amount: New bid in account currency subunits (e.g. 500 = ₹5)

    Returns:
        {success, data: {success: true, confirmation_link: "..."}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_numeric_id("ad_id", ad_id):
        return _err(err)
    if status and (err := _check_enum("status", status, _VALID_AD_STATUSES)):
        return _err(err)
    if bid_amount is not None and (err := _check_positive_int("bid_amount", bid_amount)):
        return _err(err)
    if name is None and status is None and bid_amount is None:
        return _err("At least one of name, status or bid_amount must be provided", "NO_UPDATE_FIELDS")
    logger.info("meta_update_ad ad_id=%s name=%s status=%s bid_amount=%s", ad_id, name, status, bid_amount)
    return _wrap(await meta.update_ad(token, ad_id, name=name, status=status, bid_amount=bid_amount))


@mcp.tool()
async def meta_get_ad_creatives(ad_id: str) -> dict:
    """
    Get creative details for a specific ad.

    Args:
        ad_id: Meta Ads ad ID (numeric string)

    Returns:
        {success, data: {data: [{id, name, body, title, image_url, ...}]}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_numeric_id("ad_id", ad_id):
        return _err(err)
    logger.info("meta_get_ad_creatives ad_id=%s", ad_id)
    return _wrap(await meta.get_ad_creatives(token, ad_id))


@mcp.tool()
async def meta_bulk_get_ad_creatives(ad_ids: list) -> dict:
    """
    Get creative details for multiple ads in one call.

    Args:
        ad_ids: List of Meta Ads ad IDs (numeric strings).
                Use meta_get_ads to look up IDs.

    Returns:
        {ad_id: {data: [{id, name, body, title, image_url, ...}]}, ...}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if not ad_ids:
        return _err("ad_ids is required and must not be empty")
    invalid = [aid for aid in ad_ids if not str(aid).strip().isdigit()]
    if invalid:
        return _err(
            f"Invalid ad_id(s): {invalid} — must be numeric strings. "
            "Use meta_get_ads to look up the correct IDs."
        )
    logger.info("meta_bulk_get_ad_creatives count=%d", len(ad_ids))
    return await meta.bulk_get_ad_creatives(token, ad_ids)


@mcp.tool()
async def meta_create_ad_creative(
    account_id: str,
    name: str,
    page_id: str,
    link_url: str | None = None,
    message: str = "",
    image_hash: str | None = None,
    image_url: str | None = None,
    video_id: str | None = None,
    video_url: str | None = None,
    video_thumbnail_url: str | None = None,
    headline: str | None = None,
    headlines: list | None = None,
    description: str | None = None,
    descriptions: list | None = None,
    dynamic_creative_spec: dict | None = None,
    call_to_action_type: str = "LEARN_MORE",
    instagram_actor_id: str | None = None,
    use_page_backed_instagram: bool = False,
    carousel_cards: list | None = None,
    call_phone_number: str | None = None,
    lead_gen_form_id: str | None = None,
    call_to_action_types: list | None = None,
    product_set_id: str | None = None,
    catalog_format: str | None = None,
    object_story_id: str | None = None,
    link_caption: str | None = None,
    contextual_multi_ads: dict | None = None,
    placement_assets: dict | str | None = None,
    add_music: bool | None = None,
    ai_disclosure: bool | None = None,
    creative_features_spec: dict | str | None = None,
    template_url_spec: dict | str | None = None,
    applink_treatment: str | None = None,
    deep_link_url: str | None = None,
    object_store_urls: list | str | None = None,
    source_instagram_media_id: str | None = None,
    facebook_branded_content: dict | str | None = None,
    instagram_branded_content: dict | str | None = None,
) -> dict:
    """
    Create a new ad creative (the visual/copy component of an ad).

    Required args:
        account_id: Meta Ads account ID (format: act_XXXXXXXXX)
        name: Creative name
        page_id: Facebook Page numeric ID (use meta_get_account_pages to find it)
        link_url: Destination URL (must be a valid https:// URL). Omit for messaging ads (Messenger/WhatsApp/Instagram Direct) — the CTA opens the inbox directly.
        message: Main ad body text / copy

    Optional args:
        image_hash: Hash of an uploaded image (from meta_upload_ad_image or drive_upload_to_meta)
        image_url: Publicly accessible https:// image URL
        video_id: ID of an uploaded video (from drive_upload_to_meta). Creates a video ad creative.
                  When video_id is provided, image_hash and image_url are ignored.
        video_url: Public https:// URL of a video file. Meta uploads it via /advideos
                  (file_url) then uses the resulting video_id. Prefer video_id if you
                  already have one. Not the landing-page URL.
        video_thumbnail_url: Optional thumbnail image URL to display before the video plays.
        headline: Single headline text (used as video title for video creatives)
        headlines: List of headlines for dynamic creative A/B testing (image creatives only)
        description: Single description
        descriptions: List of descriptions for dynamic creative A/B testing (image creatives only)
        dynamic_creative_spec: Dynamic creative optimization settings dict
        call_to_action_type: LEARN_MORE (default) | SHOP_NOW | SIGN_UP | BOOK_NOW | etc.
        instagram_actor_id: Instagram account numeric ID for Instagram placements
        carousel_cards: List of card dicts for carousel ads. Each card:
            {
              "link": "https://...",          (required)
              "name": "Card headline",        (optional)
              "description": "Card desc",     (optional)
              "image_hash": "abc123",         (optional, from meta_upload_ad_image)
              "image_url": "https://...",     (optional)
              "call_to_action_type": "SHOP_NOW"  (optional, defaults to call_to_action_type)
            }
            Minimum 2 cards, maximum 10 cards.
        lead_gen_form_id: Instant Form id on the Page — attaches as
            call_to_action.value.lead_gen_form_id (lead_form creatives).
        call_to_action_types: List of CTA enums for DCO asset_feed_spec
            (e.g. ["LEARN_MORE", "SHOP_NOW"]). When set with headlines/descriptions,
            builds a fuller asset_feed_spec (images, link_urls, titles, bodies, CTAs).
        deep_link_url: Opens the advertiser's app at a specific place. Written to
            the CTA value and to template_url_spec.
        object_store_urls: App store listing(s) for a "Website and app" ad set.
            Becomes link_data.app_link_spec, which Meta requires on the creative.
        applink_treatment: Where a tap goes when a deep link is set —
            "deeplink_with_web_fallback" (app, website if not installed),
            "deeplink_with_appstore_fallback", or "web_only" (the default,
            which ignores template_url_spec).
        template_url_spec: Deep link into an app — per-OS urls plus the app id,
            e.g. {"android": {"url": "myapp://p?id=1"},
                  "ios": {"url": "myapp://p?id=1"},
                  "config": {"app_id": "123"}}. Creative level, not in the
            story spec. Ignored on an object_story_id creative.
        product_set_id: Advantage+ catalog ads (Dynamic Product Ads). Live-verified
            2026-07: sits at the TOP LEVEL of the creative (sibling to
            object_story_spec); Meta renders per-item name/image/price from the
            catalog at delivery time via a "{{product.name}}" template placeholder.
        catalog_format: only with product_set_id. "single_image" or "single_video"
            makes a single-product catalog ad (template_data.format_option)
            using the product's own image/video from the
            catalog; omitted keeps the default carousel/collection.
        source_instagram_media_id: Build the creative from an Instagram post —
            a creator's post for a partnership ad, as Ads Manager does. page_id
            and instagram_actor_id are that post's identity (the creator's Page
            and Instagram account); call_to_action_type + link_url make its
            button; message / headline / media are the post's own and ignored.
        facebook_branded_content: Partnership ad sponsor on Facebook,
            {"sponsor_page_id": "<brand Page id>"}.
        instagram_branded_content: Partnership ad sponsor on Instagram,
            {"sponsor_id": "<brand Instagram account id>"}.
        object_story_id: Reuse an EXISTING Page post as the creative instead of
            building one. Format <page_id>_<post_id>, e.g.
            639847262548270_122180439524843904. When given, the creative is that
            post and nothing else — Meta treats object_story_id and
            object_story_spec as mutually exclusive, so every other creative
            argument is ignored. A LEADS ad set additionally requires the post to
            already carry an instant form, else Meta refuses the AD with
            "Choose or create an instant form for your leads campaign." (3390001).
        link_caption: Ads Manager's "Display link" — the domain shown under the
            headline (link_data.caption). Purely cosmetic: the click still goes
            to link_url. Omit it and Meta derives the domain from link_url.
        contextual_multi_ads: Multi-advertiser ads — Ads Manager's checkbox in
            "Ad setup", under Format. {"enroll_status": "OPT_IN"} lets this ad
            share an ad unit with other advertisers'; "OPT_OUT" declines.
            Omit to leave Meta's own default in place.
        add_music: Ads Manager's "Add music" checkbox. True lets Meta add a
            track on supported placements (asset_feed_spec.audios
            [{"type": "random"}]); False turns it off (audios []). Omit to
            leave Meta's own default in place. Ignored for object_story_id.
        ai_disclosure: Ads Manager's "Ad includes media created or edited with
            AI" checkbox (generative_asset_spec.transparency_metadata
            .self_disclosure). True = OPT_IN (disclosed), False = OPT_OUT.
            Omit to leave Meta's own default in place. Ignored for object_story_id.
        creative_features_spec: Advantage+ creative enhancements, ONE
            enroll_status per feature — {"image_touchups": {"enroll_status":
            "OPT_OUT"}, ...} — sent as degrees_of_freedom_spec
            .creative_features_spec. The single standard_enhancements bundle was
            removed in Marketing API v22.0, so every feature must be named
            individually; one left out may be switched on by Meta. Omit to leave
            Meta's defaults, several of which are OPT_IN. Meta silently strips
            features the ad is not eligible for, so read the creative back
            rather than trusting the request.

    Returns:
        {success, data: {id: "<creative_id>"}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")

    # Normalize account_id and CTA enum before validation
    normalized, healed = healing.normalize_inputs(account_id=account_id)
    account_id = normalized.get("account_id", account_id)
    if catalog_format and catalog_format not in ("single_image", "single_video"):
        return _err("catalog_format must be single_image or single_video (omit it for the "
                    "default carousel/collection)", "INVALID_CATALOG_FORMAT")
    if call_to_action_type:
        call_to_action_type, _ = healing.normalize_enum("call_to_action_type", call_to_action_type)

    if err := _check_account_id(account_id):
        return _err(err)
    if not name or not name.strip():
        return _err("name is required and cannot be empty")
    if err := _check_numeric_id("page_id", page_id):
        return _err(err)
    if link_url and not link_url.lower().startswith("http"):
        return _err("link_url must be a valid URL starting with http:// or https://", "INVALID_URL")
    if video_url and not video_url.lower().startswith("http"):
        return _err("video_url must be a valid URL starting with http:// or https://", "INVALID_URL")
    if err := _check_enum("call_to_action_type", call_to_action_type, _VALID_CTA_TYPES):
        return _err(err)
    if instagram_actor_id and (err := _check_numeric_id("instagram_actor_id", instagram_actor_id)):
        return _err(err)
    if source_instagram_media_id and (err := _check_numeric_id(
            "source_instagram_media_id", source_instagram_media_id)):
        return _err(err)

    # An existing-post creative carries NO copy of its own: Meta treats
    # object_story_id and object_story_spec as mutually exclusive, so message /
    # headline / carousel are gated off upstream and arrive empty by design. The
    # checks below then rejected every post-reuse row with "message (ad body text)
    # cannot be empty" BEFORE create_ad_creative's existing-post branch — which
    # ignores all of them — could run (live 2026-09-16, 3 of 3 rows).
    # An Instagram-post creative is the post's own copy too — same reason.
    if not object_story_id and not source_instagram_media_id:
        if carousel_cards is not None:
            if len(carousel_cards) < 2:
                return _err("carousel_cards must have at least 2 cards", "INVALID_CAROUSEL")
            if len(carousel_cards) > 10:
                return _err("carousel_cards cannot exceed 10 cards", "INVALID_CAROUSEL")
            for i, card in enumerate(carousel_cards):
                if not card.get("link", "").lower().startswith("http"):
                    return _err(f"carousel_cards[{i}].link must be a valid URL", "INVALID_CAROUSEL")
        else:
            if headline and headlines:
                return _err("Cannot use both headline and headlines simultaneously", "MUTUALLY_EXCLUSIVE")
            if description and descriptions:
                return _err("Cannot use both description and descriptions simultaneously", "MUTUALLY_EXCLUSIVE")
            copy_errors = validators.validate_ad_creative_copy(
                message=message or "",
                headline=headline,
                headlines=headlines,
                description=description,
                descriptions=descriptions,
                link_url=link_url,
                # A catalog creative carries a product set and renders the product's
                # own copy, so a blank message is legal here.
                allow_empty_message=bool(product_set_id),
            )
            if copy_errors:
                return _err(f"Creative copy validation failed: {'; '.join(copy_errors)}", "INVALID_CREATIVE_COPY")

    logger.info("meta_create_ad_creative account=%s page=%s name=%s cta=%s carousel=%s healed=%s",
                account_id, page_id, name, call_to_action_type, bool(carousel_cards), healed)
    return _wrap(await meta.create_ad_creative(
        token,
        account_id,
        name=name,
        page_id=page_id,
        link_url=link_url,
        message=message,
        image_hash=image_hash,
        image_url=image_url,
        video_id=video_id,
        video_url=video_url,
        video_thumbnail_url=video_thumbnail_url,
        call_to_action_type=call_to_action_type,
        instagram_actor_id=instagram_actor_id,
        use_page_backed_instagram=use_page_backed_instagram,
        copy_config={
            "headline": headline,
            "headlines": headlines,
            "description": description,
            "descriptions": descriptions,
        },
        dynamic_creative_spec=dynamic_creative_spec,
        carousel_cards=carousel_cards,
        call_phone_number=call_phone_number,
        lead_gen_form_id=lead_gen_form_id,
        call_to_action_types=call_to_action_types,
        object_story_id=object_story_id,
        link_caption=link_caption,
        contextual_multi_ads=contextual_multi_ads,
        placement_assets=_as_dict(placement_assets),
        add_music=add_music,
        ai_disclosure=ai_disclosure,
        creative_features_spec=_as_dict(creative_features_spec),
        template_url_spec=_as_dict(template_url_spec),
        applink_treatment=applink_treatment,
        deep_link_url=deep_link_url,
        object_store_urls=_as_list(object_store_urls),
        source_instagram_media_id=source_instagram_media_id,
        facebook_branded_content=_as_dict(facebook_branded_content),
        instagram_branded_content=_as_dict(instagram_branded_content),
        product_set_id=product_set_id,
        catalog_format=catalog_format,
    ))


@mcp.tool()
async def meta_get_lead_forms(page_id: str) -> dict:
    """
    List Instant Forms (leadgen forms) on a Facebook Page.

    Exchanges the user token for a Page Access Token before calling
    /{page-id}/leadgen_forms (required by Meta — user tokens return #190).

    Args:
        page_id: Facebook Page numeric ID (use meta_get_account_pages).

    Returns:
        {success, data: {forms: [{id, name, status, …}]}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_numeric_id("page_id", page_id):
        return _err(err)
    logger.info("meta_get_lead_forms page_id=%s", page_id)
    return _wrap(await meta.get_lead_forms(token, page_id))

@mcp.tool()
async def meta_update_ad_creative(
    creative_id: str,
    name: str | None = None,
    message: str | None = None,
    headline: str | None = None,
    headlines: list | None = None,
    description: str | None = None,
    descriptions: list | None = None,
    dynamic_creative_spec: dict | None = None,
    call_to_action_type: str | None = None,
) -> dict:
    """
    Update an existing ad creative. At least one field must be provided.

    Args:
        creative_id: Meta Ads creative ID (numeric string)
        name: New creative name
        message: New ad body / copy text
        headline: Single new headline (cannot combine with headlines)
        headlines: New list of headlines for dynamic creative testing
        description: Single new description (cannot combine with descriptions)
        descriptions: New list of descriptions for dynamic creative testing
        dynamic_creative_spec: New dynamic creative optimization settings
        call_to_action_type: New CTA button type (LEARN_MORE, SHOP_NOW, etc.)

    Returns:
        {success, data: {success: true}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_numeric_id("creative_id", creative_id):
        return _err(err)
    if headline and headlines:
        return _err("Cannot use both headline and headlines simultaneously", "MUTUALLY_EXCLUSIVE")
    if description and descriptions:
        return _err("Cannot use both description and descriptions simultaneously", "MUTUALLY_EXCLUSIVE")
    if call_to_action_type and (err := _check_enum("call_to_action_type", call_to_action_type, _VALID_CTA_TYPES)):
        return _err(err)
    if all(v is None for v in [name, message, headline, headlines, description, descriptions, dynamic_creative_spec, call_to_action_type]):
        return _err("At least one update field must be provided", "NO_UPDATE_FIELDS")
    logger.info("meta_update_ad_creative creative_id=%s", creative_id)
    return _wrap(await meta.update_ad_creative(
        token,
        creative_id,
        name=name,
        message=message,
        headline=headline,
        headlines=headlines,
        description=description,
        descriptions=descriptions,
        dynamic_creative_spec=dynamic_creative_spec,
        call_to_action_type=call_to_action_type,
    ))


@mcp.tool()
async def meta_upload_ad_image(
    account_id: str,
    image_path: str,
    name: str | None = None,
) -> dict:
    """
    Upload a local image file to use in ad creatives.

    Args:
        account_id: Meta Ads account ID (format: act_XXXXXXXXX)
        image_path: Absolute path to a local JPEG or PNG file
                    (must be inside the ALLOWED_IMAGE_DIR configured on the server)
        name: Optional display name for the image (defaults to filename)

    Returns:
        {success, data: {images: {<filename>: {hash: "...", url: "..."}}}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_account_id(account_id):
        return _err(err)
    if not image_path or not image_path.strip():
        return _err("image_path is required")
    logger.info("meta_upload_ad_image account=%s path=%s", account_id, image_path)
    return _wrap(await meta.upload_ad_image(token, account_id, image_path, name=name))


@mcp.tool()
async def meta_upload_ad_image_bytes(
    account_id: str,
    image_base64: str,
    filename: str = "upload.jpg",
    mime_type: str = "image/jpeg",
) -> dict:
    """
    Upload image bytes (base64) to Meta ad images. Prefer the HTTP multipart
    /llm/chat/meta-assets/upload/ endpoint from the browser; this tool is for
    agents/scripts that already hold the bytes.

    Returns:
        {success, data: {type: "image", image_hash, image_url?, …}}
    """
    import base64

    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_account_id(account_id):
        return _err(err)
    if not image_base64 or not str(image_base64).strip():
        return _err("image_base64 is required")
    try:
        raw = base64.b64decode(image_base64, validate=False)
    except Exception:
        return _err("image_base64 is not valid base64", "INVALID_BASE64")
    if len(raw) > 30 * 1024 * 1024:
        return _err("Image exceeds 30 MB Meta limit", "IMAGE_TOO_LARGE")
    logger.info(
        "meta_upload_ad_image_bytes account=%s file=%s bytes=%d",
        account_id, filename, len(raw),
    )
    return _wrap(await meta.upload_ad_image_bytes(
        token, account_id, raw, filename or "upload.jpg", mime_type or "image/jpeg",
    ))


@mcp.tool()
async def meta_upload_ad_video_bytes(
    account_id: str,
    video_base64: str,
    filename: str = "upload.mp4",
    mime_type: str = "video/mp4",
) -> dict:
    """
    Upload video bytes (base64) to Meta advideos → video_id.
    Prefer HTTP multipart /llm/chat/meta-assets/upload/ for browser uploads
    (base64 over MCP is inefficient for large videos).

    Returns:
        {success, data: {video_id, id}}
    """
    import base64

    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_account_id(account_id):
        return _err(err)
    if not video_base64 or not str(video_base64).strip():
        return _err("video_base64 is required")
    try:
        raw = base64.b64decode(video_base64, validate=False)
    except Exception:
        return _err("video_base64 is not valid base64", "INVALID_BASE64")
    if len(raw) > 200 * 1024 * 1024:
        return _err("Video exceeds 200 MB upload limit via this tool", "VIDEO_TOO_LARGE")
    name = filename or "upload.mp4"
    mime = mime_type or "video/mp4"
    logger.info(
        "meta_upload_ad_video_bytes account=%s file=%s bytes=%d",
        account_id, name, len(raw),
    )
    return _wrap(await meta.upload_ad_video_bytes(
        token, account_id, raw, name, mime, title=name,
    ))


@mcp.tool()
async def meta_get_ad_image(ad_id: str) -> dict:
    """
    Retrieve and base64-encode the image for an ad's creative (for visualization).

    Args:
        ad_id: Meta Ads ad ID (numeric string)

    Returns:
        {success, data: {image_url, image_base64, image_content_type, creative_details}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_numeric_id("ad_id", ad_id):
        return _err(err)
    logger.info("meta_get_ad_image ad_id=%s", ad_id)
    return _wrap(await meta.get_ad_image(token, ad_id))


@mcp.tool()
async def meta_get_insights(
    level: str,
    object_id: str,
    since: str | None = None,
    until: str | None = None,
    date_preset: str | None = None,
    breakdown: str | None = None,
    action_attribution_windows: list | None = None,
    time_increment: int | None = None,
    fields: list[str] | None = None,
    adset_ids: list[str] | None = None,
    ad_ids: list[str] | None = None,
    campaign_ids: list[str] | None = None,
    action_breakdowns: str | None = None,
) -> dict:
    """
    Get performance metrics for any Meta object (account, campaign, ad set, or ad).
    Use this tool for specific dates or custom date ranges.

    Scope to specific children: when querying a campaign (or account), pass
    adset_ids=[...] and/or ad_ids=[...] to return ONLY those adsets/ads (server-side
    Meta filtering). e.g. campaign report for just 2 of its 5 adsets → object_id=<campaign>,
    level="adset", adset_ids=["X","Y"]. Same idea on an adset: pass ad_ids to narrow to ads.

    Aggregate specific campaigns: object_id=<account_id>, level="account",
    campaign_ids=["A","B"] → ONE row combining just those campaigns (Meta recomputes
    CTR/CPC/CPM correctly across them).

    PREFERRED approach for fetching ALL campaigns/adsets/ads insights in one call:
        - All campaigns in an account:  object_id=<account_id>, level="campaign"
        - All adsets in an account:     object_id=<account_id>, level="adset"
        - All ads in an account:        object_id=<account_id>, level="ad"
    Do NOT call meta_get_campaigns + meta_bulk_get_campaign_insights to get all
    campaign insights — that only fetches a subset. Use this tool with the account_id
    and level="campaign" instead to get ALL campaigns in a single call.

    For rolling windows ("last 30 days", "last month" etc.) always use date_preset — never calculate since/until manually.
    Only use since/until when the user gives an explicit specific date or range.

    Args:
        object_id:  ID of the object (account ID, campaign ID, adset ID, or ad ID)
        since:      Start date YYYY-MM-DD (e.g. "2026-04-25"). Use with `until` for an explicit range.
        until:      End date YYYY-MM-DD. For a single day, set equal to since.
        date_preset: Rolling-window preset (use this instead of since/until for "last 30 days",
                    "this month", etc.). If both date_preset and since/until are given, since/until wins.
                    Valid values:
                    today | yesterday | last_3d | last_7d | last_14d | last_28d | last_30d | last_90d |
                    this_week_mon_today | this_week_sun_today | last_week_mon_sun | last_week_sun_sat |
                    this_month | last_month | this_quarter | last_quarter | this_year | last_year |
                    maximum | data_maximum
        breakdown:  Optional dimension to break results by. Valid values:
                    - "publisher_platform" — breakdown by platform (Facebook, Instagram, Audience Network)
                    - "platform_position" — breakdown by position (Feed, Stories, Reels, Search, etc.)
                    - "publisher_platform,platform_position" — full placement breakdown (platform + position)
                    - "device_platform" — breakdown by device (Mobile, Desktop)
                    - "impression_device" — breakdown by impression device
                    - "age" — breakdown by age group
                    - "gender" — breakdown by gender
                    - "country" — breakdown by country
                    - "region" — breakdown by state/province
                    When the user asks for a "placement" breakdown, pass
                    "publisher_platform,platform_position" — a placement is the
                    publisher platform AND the position together. NEVER pass the
                    literal "placement" — it is not a valid Meta API value.
                    PASS EXACTLY ONE breakdown per call. The ONLY valid combined
                    value is "publisher_platform,platform_position" (placement).
                    NEVER combine other dimensions — e.g. "age,gender,region" is
                    INVALID and Meta rejects it (#100). To break down by several
                    dimensions (age AND gender AND region), make a SEPARATE call
                    for EACH breakdown ("age", then "gender", then "region").
        level:      account | campaign | adset | ad (default: campaign)
        action_attribution_windows: e.g. ["1d_click", "7d_click"]
        time_increment: Split results into time buckets. Use 1 for daily, 7 for weekly,
                        or any N for every N days. Returns one row per time period.
                        A per-day / "date" / "day" / "daily" / "datewise" / "day-wise" /
                        "by date" / "day-by-day" / "over time" / "trend" breakdown IS a
                        time series — set time_increment=1 for it. "date"/"day" is NOT a
                        breakdown dimension; express it here.
        fields:     List of metrics to fetch. Only request what you need — fewer fields = smaller
                    response = less context used. Available fields:
                    SPEND/COST:   spend, cpm, cpc, ctr, unique_ctr, unique_clicks, frequency
                    VOLUME:       impressions, clicks, reach, inline_link_clicks
                    VIDEO:        video_play_actions, video_thruplay_watched_actions
                    CONVERSIONS:  purchases, leads, landing_page_views, link_clicks,
                                  video_views, post_engagements, purchase_roas
                    If omitted, all fields are fetched (use sparingly for large queries).

    Returns:
        {success, data}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")

    if not object_id or not object_id.strip():
        return _err("object_id is required")

    # object_id must be a real Meta ID — either act_XXXXXXX (account),
    # or a purely numeric string (campaign/adset/ad). Reject aliases/names.
    stripped = object_id.strip()
    if not (stripped.startswith("act_") or stripped.isdigit()):
        return _err(
            f"Invalid object_id '{stripped}' — must be a Meta account ID (act_XXXXXXXXX) "
            "or a numeric campaign/adset/ad ID. Do not pass account names or aliases. "
            "Call meta_get_ad_accounts to look up the correct account ID."
        )

    if err := _check_enum("level", level, _VALID_INSIGHTS_LEVELS):
        return _err(err)

    if since and until and since > until:
        return _err("since date cannot be greater than until date")

    if date_preset and (err := _check_enum("date_preset", date_preset, _VALID_INSIGHTS_PRESETS)):
        return _err(err)

    # No dates at all → the entity's natural active-period totals via Meta's
    # "maximum" preset. Without this, absence falls through to Meta's OWN API
    # default of last_30d — a silent 30-day window nobody asked for (time-scope
    # policy 2026-07-23). One aggregate row; no bloat unless time_increment is
    # explicitly requested.
    if not (since or until or date_preset):
        date_preset = "maximum"

    logger.info(
        "meta_get_insights object_id=%s level=%s since=%s until=%s date_preset=%s time_increment=%s",
        object_id, level, since, until, date_preset, time_increment
    )

    return _wrap(await meta.get_insights(
        token,
        object_id,
        since=since,
        until=until,
        time_range=date_preset,
        breakdown=breakdown,
        level=level,
        action_attribution_windows=action_attribution_windows,
        time_increment=time_increment,
        requested_fields=fields,
        adset_ids=adset_ids,
        ad_ids=ad_ids,
        campaign_ids=campaign_ids,
        action_breakdowns=action_breakdowns,
    ))

@mcp.tool()
async def meta_get_insights_comparison(
    object_id: str,
    level: str,
    period1: str,
    period2: str | None = None,
    breakdown: str | None = None,
    fields: list[str] | None = None,
    adset_ids: list[str] | None = None,
    ad_ids: list[str] | None = None,
    campaign_ids: list[str] | None = None,
    time_increment: int | str | None = None,
    action_breakdowns: str | None = None,
    exact_periods: bool = False,
) -> dict:
    """
    Period-over-period delta comparison for internal insight analysis only.
    Returns compact delta data (period1 value, period2 value, delta_pct, direction) per metric.

    USE THIS TOOL ONLY to derive insights, trends, and recommendations to present as bullet points
    or a written summary to the user.
    DO NOT use this tool to render data in a table format — use meta_get_insights for that.
    DO NOT pass breakdown when the goal is a table — call meta_get_insights with the same breakdown instead.

    PERIODS — each period (period1, period2) may be EITHER:
      • a date_preset:  today | yesterday | last_3d | last_7d | last_14d | last_28d | last_30d | last_90d |
                        this_week_mon_today | this_week_sun_today | last_week_mon_sun | last_week_sun_sat |
                        this_month | last_month | this_quarter | last_quarter | this_year | last_year
      • an explicit range:  "YYYY-MM-DD to YYYY-MM-DD"  (e.g. "2026-06-10 to 2026-06-15")
    NEVER use "maximum" or "data_maximum" as period1 — an all-time window has no prior period to compare
    against, so the baseline cannot be derived and the call fails. period1 MUST be a BOUNDED window: reuse
    the SAME date range the insights were fetched for (e.g. "2026-06-19 to 2026-07-10"), or a bounded
    preset (last_7d / last_30d / this_month). If the user gave a date range, use THAT exact range as period1.

    HOW TO CHOOSE period2 (baseline):
      • OMIT period2 for the normal case — the tool auto-derives the baseline as the EQUAL-LENGTH window
        IMMEDIATELY BEFORE period1. So "last 14 days" (period1=last_14d) → baseline = the 14 days before that;
        "2026-06-10 to 2026-06-15" → baseline = "2026-06-04 to 2026-06-09". You do NOT compute dates yourself.
      • PASS period2 ONLY when the user explicitly wants a SPECIFIC second period — e.g. year-over-year
        (period2 = the same range one year earlier) or two arbitrary ranges ("June 5-10 vs June 10-30").
        In that case just pass the dates/preset the user named; the tool uses them exactly as given.
      Do NOT pass a mismatched rolling preset as period2 (e.g. last_14d vs last_28d) — omit it instead and
      let the tool derive the correct equal-length baseline.

    Args:
        object_id:  Account ID (act_XXXXXXXXX) or campaign/adset/ad ID
        level:      account | campaign | adset | ad
        period1:    Current period — preset or "YYYY-MM-DD to YYYY-MM-DD".
        period2:    Optional baseline — preset or range. Omit to auto-derive the prior equal-length window.
        breakdown:  Optional: "publisher_platform" | "platform_position" |
                    "publisher_platform,platform_position" | "age" | "gender" |
                    "country" | "region".
                    PASS EXACTLY ONE breakdown per call. The ONLY valid combined
                    value is "publisher_platform,platform_position" (placement).
                    NEVER combine other dimensions ("age,gender,region" is INVALID —
                    Meta rejects it). Break down by several dimensions with a
                    SEPARATE call per breakdown.
        fields:     Optional metrics: spend, impressions, clicks, reach, ctr, cpc, cpm,
                    frequency, video_play_actions, video_thruplay_watched_actions,
                    inline_link_clicks, link_clicks, landing_page_views, purchases, leads
        exact_periods: Internal (Governance) only — leave unset. Fetch both
                    explicit periods exactly as given, even when they overlap.

    Returns:
        {period1, period2, entities: [{name, metrics: {field: {period1, period2, delta_pct, direction}}}]}
        (period1/period2 echo the resolved windows, e.g. "2026-06-10 to 2026-06-15".)
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")

    stripped = object_id.strip()
    if not (stripped.startswith("act_") or stripped.isdigit()):
        return _err(
            f"Invalid object_id '{stripped}' — must be act_XXXXXXXXX or numeric ID. "
            "Call meta_get_ad_accounts to look up the correct account ID."
        )
    if err := _check_enum("level", level, _VALID_INSIGHTS_LEVELS):
        return _err(err)
    if err := _check_period("period1", period1):
        return _err(err)
    if period2 is not None and (err := _check_period("period2", period2)):
        return _err(err)

    logger.info("meta_get_insights_comparison object_id=%s level=%s period1=%s period2=%s breakdown=%s",
                object_id, level, period1, period2, breakdown)
    return await meta.get_insights_comparison(
        token, object_id,
        period1_preset=period1,
        period2_preset=period2,
        level=level,
        breakdown=breakdown,
        requested_fields=fields,
        adset_ids=adset_ids,
        ad_ids=ad_ids,
        campaign_ids=campaign_ids,
        time_increment=time_increment,
        action_breakdowns=action_breakdowns,
        exact_periods=exact_periods,
    )


@mcp.tool()
async def meta_get_account_insights(
    account_id: str,
    since: str | None = None,
    until: str | None = None,
    date_preset: str | None = None,
    time_increment: int | None = None,
    breakdown: str | None = None,
    fields: list[str] | None = None,
    action_breakdowns: str | None = None,
) -> dict:
    """
    Get account-level performance summary.

    Prefer since/until for specific dates; use date_preset for rolling windows.
    For a single day set since and until to the same date (e.g. since="2026-04-25", until="2026-04-25").

    Args:
        account_id:     Meta Ads account ID (format: act_XXXXXXXXX)
        since:          Start date YYYY-MM-DD (e.g. "2026-04-25"). Use for any specific date range.
        until:          End date YYYY-MM-DD. For a single day, set equal to since.
        date_preset:    Rolling window preset (default when NO dates are given: maximum = the entity's full active lifetime).
                        Options: today | yesterday | last_3d | last_7d | last_14d | last_28d |
                        last_30d | last_90d | this_week_mon_today | this_week_sun_today |
                        last_week_mon_sun | last_week_sun_sat | this_month | last_month |
                        this_quarter | last_quarter | this_year | last_year |
                        maximum | data_maximum.
                        Ignored when since/until are set.
        time_increment: Split results into time buckets. Use 1 for daily, 7 for weekly,
                        or any N for every N days. Returns one row per time period.
                        A per-day / "date" / "day" / "daily" / "datewise" / "day-wise" /
                        "by date" / "day-by-day" / "over time" / "trend" breakdown IS a
                        time series — set time_increment=1 for it. "date"/"day" is NOT a
                        `breakdown` value; it is expressed here.
        breakdown:      Optional breakdown dimension. Valid values:
                        "publisher_platform", "platform_position", "publisher_platform,platform_position",
                        "device_platform", "impression_device", "country", "region".
                        For a "placement" breakdown pass "publisher_platform,platform_position" —
                        a placement is the platform AND position together. NEVER pass the
                        literal "placement" — it is not a valid Meta API value.
                        There is NO "date"/"day" breakdown value — a per-day/date/datewise
                        breakdown is a TIME SERIES: use time_increment=1, NOT breakdown.
                        PASS EXACTLY ONE breakdown per call. The ONLY valid combined value
                        is "publisher_platform,platform_position". NEVER combine other
                        dimensions ("age,gender,region" is INVALID — Meta rejects it #100);
                        make a SEPARATE call per breakdown.

    Returns:
        {success, data: {data: [{spend, impressions, clicks, ctr, ...}]}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_account_id(account_id):
        return _err(err)
    if since and until and since > until:
        return _err("since date cannot be after until date")
    if not since and not until:
        # No dates given → the entity's natural active-period totals, NOT a
        # silent 30-day window ("maximum" = Meta's full-lifetime preset; one
        # aggregate row, so no payload bloat — bloat comes from time_increment,
        # not window width). Time-scope policy 2026-07-23: explicit user range >
        # conversation range > no filter (= lifetime). Meta's own API default
        # for an omitted window is last_30d, which is why absence must be
        # translated here rather than passed through.
        preset = date_preset or "maximum"
        if err := _check_enum("date_preset", preset, _VALID_INSIGHTS_PRESETS):
            return _err(err)
        date_preset = preset
    logger.info("meta_get_account_insights account_id=%s since=%s until=%s preset=%s time_increment=%s breakdown=%s",
                account_id, since, until, date_preset, time_increment, breakdown)
    return _wrap(await meta.get_insights(
        token, account_id, since=since, until=until, time_range=date_preset, level="account",
        time_increment=time_increment, breakdown=breakdown, requested_fields=fields,
        action_breakdowns=action_breakdowns,
    ))


@mcp.tool()
async def meta_get_campaign_insights(
    campaign_id: str,
    since: str | None = None,
    until: str | None = None,
    date_preset: str | None = None,
    time_increment: int | None = None,
    breakdown: str | None = None,
    fields: list[str] | None = None,
    adset_ids: list[str] | None = None,
    ad_ids: list[str] | None = None,
    action_breakdowns: str | None = None,
) -> dict:
    """
    Get campaign-level performance metrics.

    Scope to specific children: pass adset_ids=[...] and/or ad_ids=[...] to return
    results for ONLY those adsets/ads under the campaign (server-side Meta filtering).

    Prefer since/until for specific dates; use date_preset for rolling windows.
    For a single day set since and until to the same date (e.g. since="2026-04-25", until="2026-04-25").

    Args:
        campaign_id:    Meta Ads campaign ID (numeric string)
        since:          Start date YYYY-MM-DD. Use for any specific date range.
        until:          End date YYYY-MM-DD. For a single day, set equal to since.
        date_preset:    Rolling window preset (default when NO dates are given: maximum = the entity's full active lifetime).
                        Options: today | yesterday | last_3d | last_7d | last_14d | last_28d |
                        last_30d | last_90d | this_week_mon_today | this_week_sun_today |
                        last_week_mon_sun | last_week_sun_sat | this_month | last_month |
                        this_quarter | last_quarter | this_year | last_year |
                        maximum | data_maximum.
                        Ignored when since/until are set.
        time_increment: Split results into time buckets. Use 1 for daily, 7 for weekly,
                        or any N for every N days. Returns one row per time period instead
                        of a single aggregated total — ideal for week-by-week comparisons.
                        A per-day / "date" / "day" / "daily" / "datewise" / "day-wise" /
                        "by date" / "day-by-day" / "over time" / "trend" breakdown IS a
                        time series — set time_increment=1 for it. "date"/"day" is NOT a
                        `breakdown` value; it is expressed here.
        breakdown:      Optional breakdown dimension. Valid values:
                        "publisher_platform", "platform_position", "publisher_platform,platform_position",
                        "device_platform", "impression_device", "country", "region".
                        For a "placement" breakdown pass "publisher_platform,platform_position" —
                        a placement is the platform AND position together. NEVER pass the
                        literal "placement" — it is not a valid Meta API value.
                        There is NO "date"/"day" breakdown value — a per-day/date/datewise
                        breakdown is a TIME SERIES: use time_increment=1, NOT breakdown.
                        PASS EXACTLY ONE breakdown per call. The ONLY valid combined value
                        is "publisher_platform,platform_position". NEVER combine other
                        dimensions ("age,gender,region" is INVALID — Meta rejects it #100);
                        make a SEPARATE call per breakdown.

    Returns:
        {success, data: {data: [{campaign_name, spend, impressions, clicks, ctr, cpc, date_start, date_stop, ...}]}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_numeric_id("campaign_id", campaign_id):
        return _err(err)
    if since and until and since > until:
        return _err("since date cannot be after until date")
    if not since and not until:
        # No dates given → the entity's natural active-period totals, NOT a
        # silent 30-day window ("maximum" = Meta's full-lifetime preset; one
        # aggregate row, so no payload bloat — bloat comes from time_increment,
        # not window width). Time-scope policy 2026-07-23: explicit user range >
        # conversation range > no filter (= lifetime). Meta's own API default
        # for an omitted window is last_30d, which is why absence must be
        # translated here rather than passed through.
        preset = date_preset or "maximum"
        if err := _check_enum("date_preset", preset, _VALID_INSIGHTS_PRESETS):
            return _err(err)
        date_preset = preset
    logger.info("meta_get_campaign_insights campaign_id=%s since=%s until=%s preset=%s time_increment=%s breakdown=%s",
                campaign_id, since, until, date_preset, time_increment, breakdown)
    return _wrap(await meta.get_insights(
        token, campaign_id, since=since, until=until, time_range=date_preset, level="campaign",
        time_increment=time_increment, breakdown=breakdown, requested_fields=fields,
        adset_ids=adset_ids, ad_ids=ad_ids, action_breakdowns=action_breakdowns,
    ))


@mcp.tool()
async def meta_bulk_get_account_insights(
    account_ids: _BulkIds,
    since: str | None = None,
    until: str | None = None,
    date_preset: str | None = None,
    breakdown: str | None = None,
    fields: list[str] | None = None,
) -> dict:
    """
    Get account-level performance summary for multiple ad accounts in one call.

    Prefer since/until for specific dates; use date_preset for rolling windows.
    For a single day set since and until to the same date (e.g. since="2026-04-25", until="2026-04-25").

    Args:
        account_ids: List of Meta ad account IDs, each format act_XXXXXXXXX (e.g. ['act_123', 'act_456']). Max 200.
        since:       Start date YYYY-MM-DD. Use for any specific date range.
        until:       End date YYYY-MM-DD. For a single day, set equal to since.
        date_preset: Rolling window. Valid values:
                     today | yesterday | last_3d | last_7d | last_14d | last_28d | last_30d | last_90d |
                     this_week_mon_today | this_week_sun_today | last_week_mon_sun | last_week_sun_sat |
                     this_month | last_month | this_quarter | last_quarter | this_year | last_year |
                     maximum | data_maximum. Ignored when since/until are set.
        breakdown:   Optional breakdown dimension. Valid values:
                     "publisher_platform", "platform_position", "publisher_platform,platform_position",
                     "device_platform", "impression_device", "country", "region".

    Returns:
        {account_id: {data: [{spend, impressions, clicks, ctr, ...}]}, ...}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if not account_ids:
        return _err("account_ids is required and must not be empty")
    invalid = [aid for aid in account_ids if _check_account_id(aid)]
    if invalid:
        return _err(
            f"Invalid account_id(s): {invalid} — each must be format 'act_XXXXXXXXX'"
        )
    if since and until and since > until:
        return _err("since date cannot be after until date")
    if not since and not until:
        # No dates given → the entity's natural active-period totals, NOT a
        # silent 30-day window ("maximum" = Meta's full-lifetime preset; one
        # aggregate row, so no payload bloat — bloat comes from time_increment,
        # not window width). Time-scope policy 2026-07-23: explicit user range >
        # conversation range > no filter (= lifetime). Meta's own API default
        # for an omitted window is last_30d, which is why absence must be
        # translated here rather than passed through.
        preset = date_preset or "maximum"
        if err := _check_enum("date_preset", preset, _VALID_INSIGHTS_PRESETS):
            return _err(err)
        date_preset = preset
    logger.info(
        "meta_bulk_get_account_insights count=%d since=%s until=%s preset=%s breakdown=%s",
        len(account_ids), since, until, date_preset, breakdown,
    )
    return await meta.bulk_get_account_insights(
        token, account_ids, since=since, until=until, date_preset=date_preset, breakdown=breakdown, requested_fields=fields,
    )


@mcp.tool()
async def meta_bulk_get_campaign_insights(
    campaign_ids: _BulkIds,
    since: str | None = None,
    until: str | None = None,
    date_preset: str | None = None,
    breakdown: str | None = None,
    fields: list[str] | None = None,
    adset_ids: list[str] | None = None,
    ad_ids: list[str] | None = None,
) -> dict:
    """
    Get campaign-level performance metrics for multiple campaigns in one call.

    Scope to specific children: pass adset_ids=[...] and/or ad_ids=[...] to restrict
    each campaign's results to only those adsets/ads (server-side Meta filtering).

    Prefer since/until for specific dates; use date_preset for rolling windows.
    For a single day set since and until to the same date (e.g. since="2026-04-25", until="2026-04-25").

    Args:
        campaign_ids: List of Meta Ads campaign IDs (numeric strings, e.g. ['120213...', '120214...']).
                      At most 200. For ALL campaigns of an account use
                      meta_get_insights(object_id=<act_id>, level="campaign") instead.
        since:        Start date YYYY-MM-DD. Use for any specific date range.
        until:        End date YYYY-MM-DD. For a single day, set equal to since.
        date_preset:  Rolling window. Valid values:
                      today | yesterday | last_3d | last_7d | last_14d | last_28d |
                      last_30d | last_90d | this_week_mon_today |
                      this_week_sun_today | last_week_mon_sun | last_week_sun_sat |
                      this_month | last_month | this_quarter | last_quarter |
                      this_year | last_year | maximum | data_maximum.
                      Use "maximum" for all-time / lifetime data — "lifetime" is NOT valid.
                      Ignored when since/until are set.
        breakdown:    Optional breakdown dimension. Valid values:
                      "publisher_platform" — by platform (Facebook, Instagram, Audience Network)
                      "platform_position" — by position (Feed, Stories, Reels, Search, etc.)
                      "publisher_platform,platform_position" — full placement breakdown (platform + position)
                      "device_platform" — by device (Mobile, Desktop)
                      "impression_device" — by impression device
                      "age" — by age group | "gender" — by gender
                      "country" | "region" (state/province)
                      When the user asks for a "placement" breakdown, pass
                      "publisher_platform,platform_position" — a placement is the platform
                      AND position together. NEVER pass the literal "placement" — it is not
                      a valid Meta API value.

    Returns:
        {campaign_id: {data: [{campaign_name, spend, impressions, clicks, ctr, cpc, ...}]}, ...}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if not campaign_ids:
        return _err("campaign_ids is required and must not be empty")
    invalid = [cid for cid in campaign_ids if not str(cid).strip().isdigit()]
    if invalid:
        return _err(
            f"Invalid campaign_id(s): {invalid} — must be numeric strings. "
            "Use meta_get_campaigns to look up the correct IDs."
        )
    if since and until and since > until:
        return _err("since date cannot be after until date")
    if not since and not until:
        # No dates given → the entity's natural active-period totals, NOT a
        # silent 30-day window ("maximum" = Meta's full-lifetime preset; one
        # aggregate row, so no payload bloat — bloat comes from time_increment,
        # not window width). Time-scope policy 2026-07-23: explicit user range >
        # conversation range > no filter (= lifetime). Meta's own API default
        # for an omitted window is last_30d, which is why absence must be
        # translated here rather than passed through.
        preset = date_preset or "maximum"
        if err := _check_enum("date_preset", preset, _VALID_INSIGHTS_PRESETS):
            return _err(err)
        date_preset = preset
    logger.info(
        "meta_bulk_get_campaign_insights count=%d since=%s until=%s preset=%s breakdown=%s",
        len(campaign_ids), since, until, date_preset, breakdown,
    )
    return await meta.bulk_get_campaign_insights(
        token, campaign_ids, since=since, until=until, date_preset=date_preset, breakdown=breakdown,
        requested_fields=fields, adset_ids=adset_ids, ad_ids=ad_ids,
    )


@mcp.tool()
async def meta_bulk_get_adset_insights(
    adset_ids: _BulkIds,
    since: str | None = None,
    until: str | None = None,
    date_preset: str | None = None,
    breakdown: str | None = None,
    fields: list[str] | None = None,
    ad_ids: list[str] | None = None,
) -> dict:
    """
    Get adset-level performance metrics for multiple ad sets in one call.

    Scope to specific children: pass ad_ids=[...] to restrict each ad set's results
    to only those ads (server-side Meta filtering).

    Prefer since/until for specific dates; use date_preset for rolling windows.
    For a single day set since and until to the same date (e.g. since="2026-04-25", until="2026-04-25").

    Args:
        adset_ids:   List of Meta Ads ad set IDs (numeric strings). At most 200. For ALL ad
                     sets of an account use meta_get_insights(object_id=<act_id>, level="adset").
        since:       Start date YYYY-MM-DD. Use for any specific date range.
        until:       End date YYYY-MM-DD. For a single day, set equal to since.
        date_preset: Rolling window. Valid values:
                     today | yesterday | last_3d | last_7d | last_14d | last_28d | last_30d | last_90d |
                     this_week_mon_today | this_week_sun_today | last_week_mon_sun | last_week_sun_sat |
                     this_month | last_month | this_quarter | last_quarter | this_year | last_year |
                     maximum | data_maximum. Ignored when since/until are set.
        breakdown:   Optional breakdown dimension. Valid values:
                     "publisher_platform" | "platform_position" | "publisher_platform,platform_position"
                     "device_platform" | "impression_device" | "age" | "gender"
                     "country" | "region". For a "placement" breakdown pass
                     "publisher_platform,platform_position" (platform AND position together);
                     NEVER pass the literal "placement" — it is not a valid Meta API value.

    Returns:
        {adset_id: {data: [{adset_name, spend, impressions, clicks, ctr, cpc, ...}]}, ...}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if not adset_ids:
        return _err("adset_ids is required and must not be empty")
    invalid = [aid for aid in adset_ids if not str(aid).strip().isdigit()]
    if invalid:
        return _err(
            f"Invalid adset_id(s): {invalid} — must be numeric strings. "
            "Use meta_get_adsets to look up the correct IDs."
        )
    if since and until and since > until:
        return _err("since date cannot be after until date")
    if not since and not until:
        # No dates given → the entity's natural active-period totals, NOT a
        # silent 30-day window ("maximum" = Meta's full-lifetime preset; one
        # aggregate row, so no payload bloat — bloat comes from time_increment,
        # not window width). Time-scope policy 2026-07-23: explicit user range >
        # conversation range > no filter (= lifetime). Meta's own API default
        # for an omitted window is last_30d, which is why absence must be
        # translated here rather than passed through.
        preset = date_preset or "maximum"
        if err := _check_enum("date_preset", preset, _VALID_INSIGHTS_PRESETS):
            return _err(err)
        date_preset = preset
    logger.info(
        "meta_bulk_get_adset_insights count=%d since=%s until=%s preset=%s breakdown=%s",
        len(adset_ids), since, until, date_preset, breakdown,
    )
    return await meta.bulk_get_adset_insights(
        token, adset_ids, since=since, until=until, date_preset=date_preset, breakdown=breakdown,
        requested_fields=fields, ad_ids=ad_ids,
    )


@mcp.tool()
async def meta_bulk_get_ad_insights(
    ad_ids: _BulkIds,
    since: str | None = None,
    until: str | None = None,
    date_preset: str | None = None,
    breakdown: str | None = None,
    fields: list[str] | None = None,
) -> dict:
    """
    Get ad-level performance metrics for multiple ads in one call.

    Prefer since/until for specific dates; use date_preset for rolling windows.
    For a single day set since and until to the same date (e.g. since="2026-04-25", until="2026-04-25").

    Args:
        ad_ids:      List of Meta Ads ad IDs (numeric strings). At most 200. For ALL ads of
                     an account use meta_get_insights(object_id=<act_id>, level="ad").
        since:       Start date YYYY-MM-DD. Use for any specific date range.
        until:       End date YYYY-MM-DD. For a single day, set equal to since.
        date_preset: Rolling window. Valid values:
                     today | yesterday | last_3d | last_7d | last_14d | last_28d | last_30d | last_90d |
                     this_week_mon_today | this_week_sun_today | last_week_mon_sun | last_week_sun_sat |
                     this_month | last_month | this_quarter | last_quarter | this_year | last_year |
                     maximum | data_maximum. Ignored when since/until are set.
        breakdown:   Optional breakdown dimension. Valid values:
                     "publisher_platform" | "platform_position" | "publisher_platform,platform_position"
                     "device_platform" | "impression_device" | "age" | "gender"
                     "country" | "region". For a "placement" breakdown pass
                     "publisher_platform,platform_position" (platform AND position together);
                     NEVER pass the literal "placement" — it is not a valid Meta API value.

    Returns:
        {ad_id: {data: [{ad_name, spend, impressions, clicks, ctr, cpc, ...}]}, ...}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if not ad_ids:
        return _err("ad_ids is required and must not be empty")
    invalid = [aid for aid in ad_ids if not str(aid).strip().isdigit()]
    if invalid:
        return _err(
            f"Invalid ad_id(s): {invalid} — must be numeric strings. "
            "Use meta_get_ads to look up the correct IDs."
        )
    if since and until and since > until:
        return _err("since date cannot be after until date")
    if not since and not until:
        # No dates given → the entity's natural active-period totals, NOT a
        # silent 30-day window ("maximum" = Meta's full-lifetime preset; one
        # aggregate row, so no payload bloat — bloat comes from time_increment,
        # not window width). Time-scope policy 2026-07-23: explicit user range >
        # conversation range > no filter (= lifetime). Meta's own API default
        # for an omitted window is last_30d, which is why absence must be
        # translated here rather than passed through.
        preset = date_preset or "maximum"
        if err := _check_enum("date_preset", preset, _VALID_INSIGHTS_PRESETS):
            return _err(err)
        date_preset = preset
    logger.info(
        "meta_bulk_get_ad_insights count=%d since=%s until=%s preset=%s breakdown=%s",
        len(ad_ids), since, until, date_preset, breakdown,
    )
    return await meta.bulk_get_ad_insights(
        token, ad_ids, since=since, until=until, date_preset=date_preset, breakdown=breakdown, requested_fields=fields,
    )


@mcp.tool()
async def meta_get_login_link() -> dict:
    """
    Get Meta OAuth authentication instructions and login URL.

    Returns:
        {success, data: {login_url, required_permissions, instructions, docs}}
    """
    token = _meta_token()
    logger.info("meta_get_login_link token_present=%s", bool(token))
    return _wrap(meta.get_login_link(token or None))


@mcp.tool()
async def meta_create_budget_schedule(
    campaign_id: str,
    budget_value: int,
    budget_value_type: str,
    time_start: int,
    time_end: int,
) -> dict:
    """
    Create a high-demand budget schedule to increase budget during peak periods.

    Args:
        campaign_id: Meta Ads campaign ID (numeric string)
        budget_value: Budget increase amount (positive integer)
        budget_value_type: ABSOLUTE (fixed extra amount) | MULTIPLIER (e.g. 2 = double the budget)
        time_start: Unix timestamp — start of the high-demand period
        time_end: Unix timestamp — end of the high-demand period (must be after time_start)

    Returns:
        {success, data: {id: "<schedule_id>"}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_numeric_id("campaign_id", campaign_id):
        return _err(err)
    if err := _check_positive_int("budget_value", budget_value):
        return _err(err)
    if err := _check_enum("budget_value_type", budget_value_type, _VALID_BUDGET_VALUE_TYPES):
        return _err(err)
    if not isinstance(time_start, int) or time_start <= 0:
        return _err("time_start must be a positive Unix timestamp", "INVALID_TIMESTAMP")
    if not isinstance(time_end, int) or time_end <= 0:
        return _err("time_end must be a positive Unix timestamp", "INVALID_TIMESTAMP")
    if time_end <= time_start:
        return _err("time_end must be greater than time_start", "INVALID_TIME_RANGE")

    # Deep validation: duration, multiplier sanity
    schedule_errors = validators.validate_budget_schedule(budget_value, budget_value_type, time_start, time_end)
    if schedule_errors:
        return _err(f"Budget schedule invalid: {'; '.join(schedule_errors)}", "INVALID_BUDGET_SCHEDULE")

    logger.info("meta_create_budget_schedule campaign=%s type=%s value=%d", campaign_id, budget_value_type, budget_value)
    return _wrap(await meta.create_budget_schedule(
        token,
        campaign_id,
        budget_value=budget_value,
        budget_value_type=budget_value_type,
        time_start=time_start,
        time_end=time_end,
    ))


@mcp.tool()
async def meta_search_interests(
    query: str,
    limit: int = 25,
) -> dict:
    """
    Search Meta interest targeting options by keyword.

    Args:
        query: Search keyword (e.g. 'fitness', 'travel', 'cooking')
        limit: Maximum results, 1–500 (default: 25)

    Returns:
        {success, data: {data: [{id, name, audience_size, path, ...}]}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if not query or not query.strip():
        return _err("query is required and cannot be empty")
    if limit < 1 or limit > 500:
        return _err("limit must be between 1 and 500", "INVALID_LIMIT")
    logger.info("meta_search_interests query=%s limit=%d", query, limit)
    return _wrap(await meta.search_interests(token, query, limit=limit))


@mcp.tool()
async def meta_get_interest_suggestions(
    interest_list: list,
    limit: int = 25,
) -> dict:
    """
    Get interest targeting suggestions based on a seed list of interests.

    Args:
        interest_list: List of interest names to base suggestions on (non-empty)
        limit: Maximum suggestions, 1–500 (default: 25)

    Returns:
        {success, data: {data: [{id, name, audience_size, ...}]}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if not interest_list:
        return _err("interest_list must be a non-empty list")
    if limit < 1 or limit > 500:
        return _err("limit must be between 1 and 500", "INVALID_LIMIT")
    logger.info("meta_get_interest_suggestions seeds=%d limit=%d", len(interest_list), limit)
    return _wrap(await meta.get_interest_suggestions(token, interest_list, limit=limit))


@mcp.tool()
async def meta_bulk_get_interest_suggestions(
    interest_lists: list,
    limit: int = 25,
) -> list:
    """
    Get interest targeting suggestions for multiple seed lists in one call.
    Each inner list is treated as an independent seed and returns its own suggestions.

    Args:
        interest_lists: List of interest-name lists — each inner list gets its own suggestions.
                        e.g. [["fitness", "yoga"], ["travel", "adventure"]]
                        Each inner list must be non-empty.
        limit: Maximum suggestions per seed list, 1–500 (default: 25)

    Returns:
        [{interest_list: [...], data: [{id, name, audience_size, ...}]}, ...]
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if not interest_lists:
        return _err("interest_lists is required and must not be empty")
    empty_inner = [i for i, il in enumerate(interest_lists) if not il]
    if empty_inner:
        return _err(f"interest_lists contains empty inner list(s) at index(es): {empty_inner}")
    if limit < 1 or limit > 500:
        return _err("limit must be between 1 and 500", "INVALID_LIMIT")
    logger.info("meta_bulk_get_interest_suggestions groups=%d limit=%d", len(interest_lists), limit)
    return await meta.bulk_get_interest_suggestions(token, interest_lists, limit=limit)


@mcp.tool()
async def meta_validate_interests(
    interest_list: list | None = None,
    interest_fbid_list: list | None = None,
) -> dict:
    """
    Validate interest names or IDs to confirm they are targetable on Meta.

    Args:
        interest_list: List of interest name strings to validate
        interest_fbid_list: List of interest numeric ID strings to validate

    At least one of interest_list or interest_fbid_list must be provided.

    Returns:
        {success, data: {data: [{id, name, valid, ...}]}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if not interest_list and not interest_fbid_list:
        return _err("Provide at least one of interest_list or interest_fbid_list")
    logger.info(
        "meta_validate_interests names=%d ids=%d",
        len(interest_list or []),
        len(interest_fbid_list or []),
    )
    return _wrap(await meta.validate_interests(
        token,
        interest_list=interest_list,
        interest_fbid_list=interest_fbid_list,
    ))


@mcp.tool()
async def meta_search_behaviors(limit: int = 50) -> dict:
    """
    Get all available behavior targeting options.

    Args:
        limit: Maximum behaviors to return, 1–500 (default: 50)

    Returns:
        {success, data: {data: [{id, name, audience_size, path, ...}]}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if limit < 1 or limit > 500:
        return _err("limit must be between 1 and 500", "INVALID_LIMIT")
    logger.info("meta_search_behaviors limit=%d", limit)
    return _wrap(await meta.search_behaviors(token, limit=limit))


@mcp.tool()
async def meta_search_demographics(
    demographic_class: str = "demographics",
    limit: int = 50,
) -> dict:
    """
    Get demographic targeting options for a specific category.

    Args:
        demographic_class: demographics | life_events | industries | income |
                           family_statuses | user_device | user_os (default: demographics)
        limit: Maximum results, 1–500 (default: 50)

    Returns:
        {success, data: {data: [{id, name, description, ...}]}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_enum("demographic_class", demographic_class, _VALID_DEMOGRAPHIC_CLASSES):
        return _err(err)
    if limit < 1 or limit > 500:
        return _err("limit must be between 1 and 500", "INVALID_LIMIT")
    logger.info("meta_search_demographics class=%s limit=%d", demographic_class, limit)
    return _wrap(await meta.search_demographics(token, demographic_class=demographic_class, limit=limit))


@mcp.tool()
async def meta_search_geo_locations(
    query: str,
    location_types: list | None = None,
    limit: int = 25,
) -> dict:
    """
    Search geographic locations for targeting.

    Args:
        query: Location search term (e.g. 'New York', 'California', 'Japan')
        location_types: Optional filter — list of: 'country', 'region', 'city', 'zip', 'geo_market'
        limit: Maximum results, 1–500 (default: 25)

    Returns:
        {success, data: {data: [{key, name, type, country_code, ...}]}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if not query or not query.strip():
        return _err("query is required and cannot be empty")
    if limit < 1 or limit > 500:
        return _err("limit must be between 1 and 500", "INVALID_LIMIT")
    if location_types:
        for lt in location_types:
            if lt not in _VALID_LOCATION_TYPES:
                return _err(
                    f"Invalid location_type '{lt}' — must be one of: {', '.join(sorted(_VALID_LOCATION_TYPES))}",
                )
    logger.info("meta_search_geo_locations query=%s types=%s limit=%d", query, location_types, limit)
    return _wrap(await meta.search_geo_locations(token, query, location_types=location_types, limit=limit))


@mcp.tool()
async def meta_search_ad_locales(
    query: str = "",
    limit: int = 25,
) -> dict:
    """
    Search Meta's ad languages, turning a language NAME into the numeric
    `targeting.locales` key an ad set needs.

    Args:
        query: Language name (e.g. 'Hindi', 'English'). Empty returns every
            locale Meta supports (92 as of 2026-09-16).
        limit: Maximum results, 1-500 (default: 25)

    Returns:
        {success, data: {data: [{key, name}]}}

    A name can be ambiguous — 'English' matches English (US) 6, English (UK) 24
    and English (All) 1001 — so the caller picks rather than this guessing.
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if limit < 1 or limit > 500:
        return _err("limit must be between 1 and 500", "INVALID_LIMIT")
    logger.info("meta_search_ad_locales query=%r limit=%d", query, limit)
    return _wrap(await meta.search_ad_locales(token, query or "", limit=limit))


@mcp.tool()
async def meta_search_detailed_targeting(
    account_id: str,
    query: str,
    limit: int = 25,
) -> dict:
    """
    Search Meta detailed targeting (interests, behaviours, demographics, income,
    life events, relationship / education status …) by NAME, for one ad account.

    Unlike meta_search_targeting, no type is needed: every match carries its
    `type`, which is the `targeting.flexible_spec` key it goes under.

    Args:
        account_id: Meta Ads account ID (act_XXXXXXXXX)
        query: Name to search, e.g. 'Cricket', 'Married', 'Household income'
        limit: Maximum results, 1-100 (default 25)

    Returns:
        {success, data: {data: [{id, name, type, path, …}]}}
        Results are fuzzy — match the name exactly before using one.
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_account_id(account_id):
        return _err(err)
    if not (query or "").strip():
        return _err("query is required", "MISSING_QUERY")
    if limit < 1 or limit > 100:
        return _err("limit must be between 1 and 100", "INVALID_LIMIT")
    logger.info("meta_search_detailed_targeting account=%s query=%r", account_id, query)
    return _wrap(await meta.search_detailed_targeting(token, account_id, query.strip(), limit=limit))


@mcp.tool()
async def meta_validate_targeting_ids(
    account_id: str,
    ids: list | str,
) -> dict:
    """
    Look up detailed-targeting ids for one ad account: each id's `type` (the
    `targeting.flexible_spec` key — interests, behaviors, user_adclusters,
    family_statuses …), its `name`, and whether this account may use it.
    Covers every type; meta_validate_interests covers interests only.

    Args:
        account_id: Meta Ads account ID (act_XXXXXXXXX)
        ids: List of targeting ids (or a JSON / comma-separated string)

    Returns:
        {success, data: {data: [{id, name, type, valid}]}}. A retired,
        region-restricted or unknown id comes back valid=false.
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_account_id(account_id):
        return _err(err)
    if isinstance(ids, str):
        try:
            ids = json.loads(ids) if ids.strip().startswith("[") else ids.split(",")
        except json.JSONDecodeError as exc:
            return _err(f"ids looks like JSON but did not parse: {exc}", "INVALID_IDS")
    ids = [str(i).strip() for i in (ids or []) if str(i).strip()]
    if not ids:
        return _err("ids is required", "MISSING_IDS")
    logger.info("meta_validate_targeting_ids account=%s n=%d", account_id, len(ids))
    return _wrap(await meta.validate_targeting_ids(token, account_id, ids))


@mcp.tool()
async def meta_search(
    query: str,
    account_id: str | None = None,
) -> dict:
    """
    Generic search across Meta objects: pages, accounts, campaigns, ads.

    Args:
        query: Search string (e.g. 'active campaigns', 'Summer Sale', 'Injury Payouts pages')
        account_id: Optional account ID to narrow campaign search (format: act_XXXXXXXXX)

    Returns:
        {success, data: {query: "...", matches: [{type, id, name, ...}]}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if not query or not query.strip():
        return _err("query is required and cannot be empty")
    if account_id and (err := _check_account_id(account_id)):
        return _err(err)
    logger.info("meta_search query=%s account_id=%s", query, account_id)
    return _wrap(await meta.search(token, query, account_id=account_id))


@mcp.tool()
async def meta_search_targeting(
    query: str,
    targeting_type: str,
    limit: int = 20,
) -> dict:
    """
    Search Meta targeting options for use in ad set targeting.

    Args:
        query: Search keyword — e.g. 'cricket', 'yoga', 'India', 'Android'
        targeting_type: Category to search. Must be one of:
            interests, behaviors, life_events, education, work_positions,
            industries, family_statuses, relationship_statuses, income,
            net_worth, home_ownership, generation, user_device, user_os,
            geo_locations
        limit: Max results to return

    Returns a list of matching items with their id and name, which can be used
    directly in the targeting spec when creating or updating an ad set.
    """
    token = _meta_token()
    if not token:
        return {"error": _NO_META}
    return await meta.search_targeting(token, query, targeting_type, limit=limit)


@mcp.tool()
async def meta_create_lead_gen_form(
    page_id: str,
    name: str,
    questions: list,
    privacy_policy_url: str,
    headline: str | None = None,
    description: str | None = None,
    follow_up_action_url: str | None = None,
    context_card_title: str | None = None,
    context_card_description: str | None = None,
    # The intro card's layout and its button, and the thank-you screen's button,
    # phone and country code. `platforms/meta.create_lead_gen_form` has always
    # taken all five and the rulebook has always emitted them (lf_intro_layout →
    # _lead_form.context_card_style, lf_intro_button_text, lf_thankyou_button_
    # text, lf_thankyou_phone); only this wrapper stopped naming them, so they
    # were dropped between the two halves of the same feature.
    context_card_style: str | None = None,
    context_card_button_text: str | None = None,
    thank_you_title: str | None = None,
    thank_you_body: str | None = None,
    thank_you_website_url: str | None = None,
    thank_you_cta_type: str | None = None,
    thank_you_button_text: str | None = None,
    thank_you_phone: str | None = None,
    thank_you_country_code: str | None = None,
    is_optimized_for_quality: bool | None = None,
    locale: str = "en_US",
) -> dict:
    """
    Create a Meta lead gen form on a Facebook Page.

    Args:
        page_id: Facebook Page ID to create the form on (numeric string)
        name: Internal name of the form (not shown to users)
        questions: List of question objects. Each question must have a "type" field.
            Built-in types (no label/key needed):
                FULL_NAME, FIRST_NAME, LAST_NAME, EMAIL, PHONE,
                STREET_ADDRESS, CITY, STATE, ZIP, COUNTRY, DATE_OF_BIRTH
            Custom question example:
                {"type": "CUSTOM", "label": "What is your budget?", "key": "budget"}
            Multiple choice example:
                {"type": "CUSTOM", "label": "Preferred time?", "key": "time",
                 "options": [{"value": "Morning"}, {"value": "Evening"}]}
        privacy_policy_url: URL to your privacy policy (required by Meta)
        headline: Main headline displayed at the top of the form (shown to users)
        description: Subtext shown below the headline on the form (shown to users)
        follow_up_action_url: URL to redirect users after form submission
        context_card_title: Headline shown on the intro card before the form
        context_card_description: Body text on the intro card
        thank_you_title: Title on the thank-you screen after submission
        thank_you_body: Body text on the thank-you screen
        thank_you_website_url: Link button URL on the thank-you screen
        thank_you_cta_type: CTA button type on thank-you screen —
            VIEW_WEBSITE | DOWNLOAD | CALL_BUSINESS | SAVE_CONTACT
        is_optimized_for_quality: form type — True = "Higher intent" (adds a
            review step for better lead quality), False/None = "More volume"
        locale: Form locale (default: en_US)

    Returns:
        {success, data: {id: "<form_id>"}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if not page_id or not page_id.strip().lstrip("-").isdigit():
        return _err("page_id must be a numeric string", "INVALID_PAGE_ID")
    if not name:
        return _err("name is required", "MISSING_FIELD")
    if not questions or not isinstance(questions, list):
        return _err("questions must be a non-empty list", "MISSING_FIELD")
    if not privacy_policy_url:
        return _err("privacy_policy_url is required", "MISSING_FIELD")

    # The rulebook's META_LEAD_QUESTION_TYPES, which is what the template's
    # prefill dropdown offers. This list held 11 of those 33, so the sheet showed
    # options that could never be created: a DATE_TIME (appointment) question was
    # refused here with "unknown type", and so would every National ID, WORK_EMAIL
    # and COMPANY_NAME row (live 2026-09-16).
    #
    # DATE_OF_BIRTH was in the old set and is NOT in the rulebook — Meta's own
    # name is DOB, and nothing upstream ever emitted DATE_OF_BIRTH. Kept anyway so
    # a hand-written caller that used it does not start failing; both resolve to
    # the same Meta question.
    valid_builtin_types = frozenset({
        "FULL_NAME", "FIRST_NAME", "LAST_NAME", "EMAIL", "PHONE",
        "STREET_ADDRESS", "CITY", "STATE", "ZIP", "COUNTRY",
        "DOB", "DATE_OF_BIRTH", "DATE_TIME",
        "JOB_TITLE", "WORK_EMAIL", "WORK_PHONE_NUMBER", "COMPANY_NAME",
        "GENDER", "MARITIAL_STATUS", "RELATIONSHIP_STATUS", "MILITARY_STATUS",
        "EDUCATION_LEVEL", "WEBSITE", "POST_CODE", "PROVINCE",
        "ADDRESS_LINE_TWO", "WHATSAPP_NUMBER",
        # National ID questions — one per country, Meta rejects the wrong one.
        "ID_CPF", "ID_AR_DNI", "ID_PE_DNI", "ID_CL_RUT", "ID_CO_CC",
        "ID_EC_CI", "ID_MX_RFC",
    })
    for i, q in enumerate(questions):
        if not isinstance(q, dict) or "type" not in q:
            return _err(f"questions[{i}] must be a dict with a 'type' field", "INVALID_QUESTION")
        if q["type"] == "CUSTOM" and not q.get("label"):
            return _err(f"questions[{i}]: CUSTOM type requires a 'label' field", "INVALID_QUESTION")
        if q["type"] not in valid_builtin_types and q["type"] != "CUSTOM":
            return _err(
                f"questions[{i}]: unknown type '{q['type']}'. "
                f"Valid types: {', '.join(sorted(valid_builtin_types))}, CUSTOM",
                "INVALID_QUESTION_TYPE",
            )

    logger.info("meta_create_lead_gen_form page_id=%s name=%s questions=%d", page_id, name, len(questions))
    return _wrap(await meta.create_lead_gen_form(
        token,
        page_id=page_id,
        name=name,
        questions=questions,
        privacy_policy_url=privacy_policy_url,
        headline=headline,
        description=description,
        follow_up_action_url=follow_up_action_url,
        context_card_title=context_card_title,
        context_card_description=context_card_description,
        context_card_style=context_card_style,
        context_card_button_text=context_card_button_text,
        thank_you_title=thank_you_title,
        thank_you_body=thank_you_body,
        thank_you_website_url=thank_you_website_url,
        thank_you_cta_type=thank_you_cta_type,
        thank_you_button_text=thank_you_button_text,
        thank_you_phone=thank_you_phone,
        thank_you_country_code=thank_you_country_code,
        is_optimized_for_quality=is_optimized_for_quality,
        locale=locale,
    ))


# ---------------------------------------------------------------------------
# Page & Post Organic Tools
# ---------------------------------------------------------------------------

@mcp.tool()
async def meta_get_page_posts(
    page_id: str,
    limit: int = 25,
    fields: str | None = None,
) -> dict:
    """
    List posts published on a Facebook Page.

    Args:
        page_id: Facebook Page ID (numeric string)
        limit: Max number of posts to return (default 25)
        fields: Comma-separated fields to return. Defaults to:
            id, message, story, created_time, full_picture, permalink_url,
            likes.summary(true), comments.summary(true), shares, reactions.summary(true)

    Returns:
        {data: [{id, message, created_time, permalink_url, likes, comments, shares, reactions}]}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    logger.info("meta_get_page_posts page_id=%s limit=%s", page_id, limit)
    return _wrap(await meta.get_page_posts(token, page_id, limit=limit, fields=fields))


@mcp.tool() 
async def meta_get_post_comments(
    post_id: str,
    limit: int = 50,
    summary: bool = True,
) -> dict:
    """
    Fetch comments on a specific Facebook post.

    Args:
        post_id: Post ID (format: page_id_post_id or numeric)
        limit: Max number of comments to return (default 50)
        summary: Include total comment count summary (default True)

    Returns:
        {data: [{id, message, from, created_time, like_count, comment_count}], summary: {total_count}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    logger.info("meta_get_post_comments post_id=%s limit=%s", post_id, limit)
    return _wrap(await meta.get_post_comments(token, post_id, limit=limit, summary=summary))


@mcp.tool()
async def meta_get_post_reactions(
    post_id: str,
    limit: int = 100,
    reaction_type: str = "TOTAL",
) -> dict:
    """
    Fetch reactions on a Facebook post.

    Args:
        post_id: Post ID (format: page_id_post_id or numeric)
        limit: Max number of reactions to return (default 100)
        reaction_type: TOTAL | LIKE | LOVE | WOW | HAHA | SAD | ANGRY
            Use TOTAL (default) to get a summary of all reaction counts.

    Returns:
        {data: [{id, name, type}], summary: {total_count, viewer_reaction}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    rt = reaction_type.upper()
    valid_types = {"TOTAL", "LIKE", "LOVE", "WOW", "HAHA", "SAD", "ANGRY"}
    if rt not in valid_types:
        return _err(f"Invalid reaction_type '{reaction_type}'. Must be one of: {', '.join(sorted(valid_types))}", "INVALID_REACTION_TYPE", "validation")
    logger.info("meta_get_post_reactions post_id=%s reaction_type=%s", post_id, rt)
    return _wrap(await meta.get_post_reactions(token, post_id, limit=limit, reaction_type=rt))


@mcp.tool()
async def meta_get_page_insights(
    page_id: str,
    metrics: list | None = None,
    period: str = "day",
    date_preset: str = "last_30d",
) -> dict:
    """
    Fetch organic page-level metrics from the Graph API.
    Automatically exchanges to a Page Access Token (required by Meta for page insights).

    Args:
        page_id: Facebook Page ID — use meta_get_account_pages to find it
        metrics: List of metric names. Defaults to:
            page_impressions, page_impressions_unique, page_post_engagements,
            page_views_total, page_fan_adds_unique, page_fan_removes_unique
        period: Aggregation period — day | week | days_28 | month | lifetime
        date_preset: Date range preset (default: last_30d). Same options as insights tools.

    Returns:
        {data: [{name, period, values: [{value, end_time}], title}]}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    logger.info("meta_get_page_insights page_id=%s period=%s date_preset=%s", page_id, period, date_preset)
    return _wrap(await meta.get_page_insights(token, page_id, metrics=metrics, period=period, date_preset=date_preset))


@mcp.tool()
async def meta_get_post_insights(post_id: str) -> dict:
    """
    Fetch per-post organic insights — impressions, reach, engagement, clicks, reactions.

    Args:
        post_id: Post ID (format: page_id_post_id or numeric)

    Returns:
        {data: [{name, period, values, title}]} with metrics:
            post_impressions, post_impressions_unique, post_engaged_users,
            post_reactions_by_type_total, post_clicks, post_video_views
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    logger.info("meta_get_post_insights post_id=%s", post_id)
    return _wrap(await meta.get_post_insights(token, post_id))


# ---------------------------------------------------------------------------
# A/B Testing (Split Tests)
# ---------------------------------------------------------------------------

@mcp.tool()
async def meta_create_ab_test(
    business_id: str,
    name: str,
    campaign_ids: list,
    end_time: str,
    start_time: str | None = None,
) -> dict:
    """
    Create a campaign-level A/B split test (Ad Study) on Meta Ads.

    Each campaign becomes one test cell. Meta assigns mutually exclusive audiences
    so there is no overlap between cells. Traffic is split evenly across all cells.

    All campaigns must share the same objective. Create campaigns first with
    meta_create_campaign, then call this tool. Results are viewed via meta_get_ab_test.

    Args:
        business_id: Meta Business Manager ID (numeric, e.g. '123456789').
                     NOT the ad account ID — this is the Business Manager ID found
                     in Business Settings → Business Info.
        name: Descriptive name for the test (e.g. "Conversion vs Traffic — June 2025")
        campaign_ids: List of 2–5 campaign IDs to compare (each is one test cell).
                      Traffic is split equally across all cells.
        end_time: ISO 8601 datetime when the test ends (e.g. '2025-06-01T00:00:00+05:30').
                  Minimum recommended duration: 7 days for statistical significance.
        start_time: ISO 8601 datetime to start the test (optional — defaults to now)

    Returns:
        {success, data: {id: "<study_id>"}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")

    business_id = str(business_id).strip()
    if not business_id or not business_id.isdigit():
        return _err(
            "business_id must be a numeric Meta Business Manager ID (e.g. '123456789'). "
            "Find it in Business Settings → Business Info. Do NOT use the ad account ID (act_...).",
            "INVALID_BUSINESS_ID",
        )
    if not name or not name.strip():
        return _err("name is required and cannot be empty")
    if not isinstance(campaign_ids, list) or len(campaign_ids) < 2:
        return _err("campaign_ids must be a list of at least 2 campaign IDs", "INVALID_CELLS")
    if len(campaign_ids) > 5:
        return _err("campaign_ids cannot exceed 5 campaigns (Meta maximum)", "INVALID_CELLS")
    invalid = [cid for cid in campaign_ids if not str(cid).strip().isdigit()]
    if invalid:
        return _err(
            f"Invalid campaign_id(s): {invalid} — must be numeric strings",
            "INVALID_CELLS",
        )
    if not end_time:
        return _err("end_time is required", "MISSING_END_TIME")
    # Accept both ISO 8601 strings and Unix timestamps (the MCP connector may convert datetimes)
    end_time = str(end_time)
    if not end_time.lstrip("-").isdigit():
        if err := _check_iso8601("end_time", end_time):
            return _err(err)
    if start_time is not None:
        start_time = str(start_time)
        if not start_time.lstrip("-").isdigit():
            if err := _check_iso8601("start_time", start_time):
                return _err(err)

    logger.info(
        "meta_create_ab_test business_id=%s name=%s campaigns=%s",
        business_id, name, campaign_ids,
    )
    return _wrap(await meta.create_ab_test(
        token,
        business_id,
        name=name,
        campaign_ids=[str(cid) for cid in campaign_ids],
        end_time=end_time,
        start_time=start_time,
    ))


@mcp.tool()
async def meta_get_ab_test(abtest_id: str) -> dict:
    """
    Get the current status and results of a Meta A/B split test.

    Returns which cell is winning, current confidence level reached,
    spend and performance per cell, and whether a winner has been declared.

    Args:
        abtest_id: A/B test ID returned by meta_create_ab_test (numeric string)

    Returns:
        {success, data: {id, name, status, winner, confidence_level, cells: [...], kpi_results, end_time}}
    """
    token = _meta_token()
    if not token:
        return _err(_NO_META, "NO_TOKEN", "validation")
    if err := _check_numeric_id("abtest_id", abtest_id):
        return _err(err)
    logger.info("meta_get_ab_test abtest_id=%s", abtest_id)
    return _wrap(await meta.get_ab_test(token, abtest_id))


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    # httpx logs every request URL at INFO — Graph URLs carry ?access_token=…,
    # so user tokens landed in container logs. Keep httpx/httpcore at WARNING.
    for _noisy in ("httpx", "httpcore"):
        logging.getLogger(_noisy).setLevel(logging.WARNING)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    _inner = mcp.streamable_http_app()
    app = HeaderExtractMiddleware(_inner)

    uvicorn.run(
        app,
        host=os.environ.get("META_TOOLS_HOST", "127.0.0.1"),
        port=int(os.environ.get("META_TOOLS_PORT", "8080")),
        log_level="info",
        proxy_headers=True,
        forwarded_allow_ips="*",
    )