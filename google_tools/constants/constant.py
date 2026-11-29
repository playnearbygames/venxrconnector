# ── Insights row cap ─────────────────────────────────────────────────────────
#
# `ga.search()` auto-paginates over gRPC with no cap of its own — a 50,000-
# campaign account would stream all 50,000 rows into one Python list with no
# safety limit and no way for a caller to tell a complete result from one that
# simply never hit a problem yet. This is an explicit, configurable ceiling,
# not a silent truncation: `_sync_get_insights` stops at this many rows and
# says so (`truncated: true`) rather than returning a partial list that looks
# exactly like a complete one.
GA_INSIGHTS_ROW_LIMIT = 5000

# ── MCC detection queries ────────────────────────────────────────────────────

GAQL_IS_MANAGER = "SELECT customer.manager FROM customer LIMIT 1"

GAQL_LIST_CLIENT_ACCOUNTS = """
    SELECT
      customer_client.id,
      customer_client.manager,
      customer_client.level
    FROM customer_client
    WHERE customer_client.level = 1
"""

# Same, but the ENTIRE descendant tree (all levels) — used to discover a client
# account's parent manager when the client is queried directly (e.g. resolved from
# the entity store) so login-customer-id can be set.
GAQL_ALL_CLIENT_ACCOUNTS = """
    SELECT
      customer_client.id,
      customer_client.manager,
      customer_client.level
    FROM customer_client
"""

# ── MCC account cache ─────────────────────────────────────────────────────────

MCC_CACHE_TTL_SECONDS = 600  # 10 min: warm the whole account→manager tree once,
# then serve every lookup from cache. Re-scans after this window to pick up newly
# added accounts/managers.

MCC_ERROR_CACHE_TTL_SECONDS = 30
# An entry written because the lookup FAILED is not an answer about the account,
# so it does not get an answer’s lifetime. Seconds, not minutes: long enough to
# stop a hard-failing account re-scanning the whole tree on every call, short
# enough that one transient error cannot define that account for a full cache
# window — which is how a missing login-customer-id used to persist long after
# the error that caused it had passed.

# ── Conversion categories ─────────────────────────────────────────────────────

VALID_CONVERSION_CATEGORIES = {
    "DEFAULT", "PAGE_VIEW", "PURCHASE", "SIGNUP", "DOWNLOAD",
    "ADD_TO_CART", "BEGIN_CHECKOUT", "SUBSCRIBE_PAID", "PHONE_CALL_LEAD",
    "IMPORTED_LEAD", "SUBMIT_LEAD_FORM", "BOOK_APPOINTMENT", "REQUEST_QUOTE",
    "GET_DIRECTIONS", "OUTBOUND_CLICK", "CONTACT", "ENGAGEMENT", "STORE_VISIT",
    "STORE_SALE", "QUALIFIED_LEAD", "CONVERTED_LEAD",
}

# ── Numeric-id validation ─────────────────────────────────────────────────────
# Id fields that must be a numeric Google Ads resource id (or a list of them),
# never a name or another platform's id format — see server._check_numeric_id.
# Deliberately excludes fields that are legitimately non-numeric by design:
#   app_id (Android package name or iOS numeric id), geo_target_constant_id
#   (explicitly accepts a location NAME, resolved server-side), file_ids
#   (Google Drive file ids), youtube_url_or_id (URL or id). customer_id /
#   login_customer_id have their own stricter exact-10-digit rule elsewhere.
ID_FIELDS_TO_VALIDATE = (
    "campaign_id", "campaign_ids",
    "ad_group_id", "ad_group_ids",
    "ad_id", "ad_ids",
    "criterion_id",
    "keyword_id", "keyword_ids",
    "asset_group_id",
    "campaign_budget_id",
    "base_campaign_id",
    "experiment_id",
    "language_id", "language_ids",
    "location_ids",
    "user_list_id", "user_list_ids",
    "merchant_id",
)

SUPPORTED_ASSET_MIME_TYPES = {
    "image/jpeg", "image/jpg", "image/png", "image/gif",
    "image/webp", "image/tiff", "image/bmp",
}

MIME_TO_GOOGLE_ADS_ENUM = {
    "image/jpeg": "IMAGE_JPEG",
    "image/jpg": "IMAGE_JPEG",
    "image/png": "IMAGE_PNG",
    "image/gif": "IMAGE_GIF",
    "image/webp": "IMAGE_WEBP",
    "image/tiff": "IMAGE_TIFF",
    "image/bmp": "IMAGE_BMP",
}

"""Shared constants for the Google Ads MCP service."""

# Fields returned by the performance tools that identify an entity / segment
# (campaign, ad group, ad, keyword, device, location, date, …) rather than a
# numeric metric. Used by the period-over-period comparison to know which
# columns to join on / skip when computing deltas.
GA_ID_FIELDS = {
    "campaign_id", "campaign_name", "ad_group_id", "ad_group_name", "asset_group_id", "asset_group_name",
    "ad_id", "ad_name", "ad_type", "criterion_id", "keyword_text", "match_type",
    "device", "date", "country_criterion_id", "location_name", "location_type", "status", "search_term",
    "day_of_week", "hour", "network", "account_id", "account_name", "gender", "age_range",
}

# ENTITY (id/name) dims only — stripped when aggregating selected entities into a
# single combined result. Breakdown dims (device/date/gender/age_range/network/…)
# are deliberately EXCLUDED so an aggregation WITH a breakdown still groups per
# segment (e.g. combined-by-age) instead of collapsing everything into one row.
GA_ENTITY_DIMS = {
    "campaign_id", "campaign_name", "ad_group_id", "ad_group_name", "asset_group_id", "asset_group_name",
    "ad_id", "ad_name", "ad_type", "criterion_id", "keyword_text", "match_type",
    "status", "account_id", "account_name",
}

# ── Unified insights (google_ads_get_insights) GAQL building blocks ──────────

# insights level → GAQL FROM resource.
GA_LEVEL_RESOURCE = {
    "account":  "customer",
    "campaign": "campaign",
    "ad_group": "ad_group",
    "ad":       "ad_group_ad",
    "keyword":  "keyword_view",
    # Performance Max has no ad groups: its unit under a campaign is the ASSET GROUP.
    "asset_group": "asset_group",
}

# Segment breakdowns — addable to any resource via segments.* (they attach as an
# extra SELECT column on the normal level query, no dedicated view needed).
# The full GAQL segment catalog; GA_SEGMENT_SELECT is derived from it below so the
# breakdown key is just the field name after "segments." (e.g. "geo_target_city").
GOOGLE_ADS_SEGMENT_BREAKDOWNS = [
    # Time
    "segments.date", "segments.day_of_week", "segments.hour", "segments.week",
    "segments.month", "segments.month_of_year", "segments.quarter", "segments.year",
    # Device
    "segments.device",
    # Network
    "segments.ad_network_type",
    # Geography
    "segments.geo_target_airport", "segments.geo_target_canton",
    "segments.geo_target_city", "segments.geo_target_country",
    "segments.geo_target_county", "segments.geo_target_district",
    "segments.geo_target_metro", "segments.geo_target_most_specific_location",
    "segments.geo_target_postal_code", "segments.geo_target_province",
    "segments.geo_target_region", "segments.geo_target_state",
    # Clicks
    "segments.click_type",
    # Conversions
    "segments.conversion_action", "segments.conversion_action_category",
    "segments.conversion_action_name", "segments.conversion_adjustment",
    "segments.conversion_attribution_event_type", "segments.conversion_lag_bucket",
    "segments.conversion_or_adjustment_lag_bucket", "segments.external_conversion_source",
    # Search
    "segments.search_engine_results_page_type", "segments.search_subcategory",
    "segments.search_term", "segments.search_term_match_source",
    "segments.search_term_match_type", "segments.search_term_targeting_status",
    # Keywords
    "segments.keyword.ad_group_criterion", "segments.keyword.info.match_type",
    "segments.keyword.info.text", "segments.match_type",
    # Shopping
    "segments.product_aggregator_id", "segments.product_brand",
    "segments.product_category_level1", "segments.product_category_level2",
    "segments.product_category_level3", "segments.product_category_level4",
    "segments.product_category_level5", "segments.product_channel",
    "segments.product_channel_exclusivity", "segments.product_condition",
    "segments.product_country", "segments.product_custom_attribute0",
    "segments.product_custom_attribute1", "segments.product_custom_attribute2",
    "segments.product_custom_attribute3", "segments.product_custom_attribute4",
    "segments.product_feed_label", "segments.product_item_id",
    "segments.product_language", "segments.product_merchant_id",
    "segments.product_store_id", "segments.product_title",
    "segments.product_type_l1", "segments.product_type_l2",
    "segments.product_type_l3", "segments.product_type_l4", "segments.product_type_l5",
    # Assets
    "segments.asset_interaction_target.asset",
    "segments.asset_interaction_target.interaction_on_this_asset",
    # Landing pages
    "segments.landing_page_source",
    # Hotel
    "segments.hotel_country",
    # Audience
    "segments.new_versus_returning_customers",
    # SKAdNetwork
    "segments.sk_ad_network_conversion_value",
    # Ad characteristics
    "segments.ad_destination_type", "segments.ad_format_type", "segments.ad_group",
    "segments.ad_using_product_data", "segments.ad_using_video",
    # Budget
    "segments.budget_campaign_association_status.campaign",
    "segments.budget_campaign_association_status.status",
    # Campaign
    "segments.campaign",
    # Activity
    "segments.activity_account_id", "segments.activity_city",
    "segments.activity_country", "segments.activity_rating", "segments.activity_state",
    # External
    "segments.external_activity_id",
    # Placement
    "segments.slot",
    # Webpage
    "segments.webpage",
    # Allowlisted
    "segments.adjusted_age_range", "segments.adjusted_gender",
]

# breakdown key (name after "segments.") → full GAQL field. Auto-derived so adding
# a field above is the ONLY edit needed.
GA_SEGMENT_SELECT = {f.split(".", 1)[1]: f for f in GOOGLE_ADS_SEGMENT_BREAKDOWNS}
# Back-compat friendly aliases (the planner/prompts use these short names).
GA_SEGMENT_SELECT["network"] = "segments.ad_network_type"

# Resource-based breakdowns — these need their OWN GAQL resource (not segments.*).
#   breakdown: (FROM resource, breakdown SELECT field)
# Available at account / campaign / ad_group level only (ad-group-grained views).
GA_RESOURCE_BREAKDOWN = {
    "gender":          ("gender_view",          "ad_group_criterion.gender.type"),
    "age":             ("age_range_view",       "ad_group_criterion.age_range.type"),
    "location":        ("geographic_view",      "geographic_view.country_criterion_id"),
    "income_range":    ("income_range_view",    "ad_group_criterion.income_range.type"),
    "parental_status": ("parental_status_view", "ad_group_criterion.parental_status.type"),
}

# Dimension SELECT to pair with a resource breakdown, by level (account → none,
# since these views don't expose customer.* fields).
GA_RESOURCE_DIM_SELECT = {
    "account":  "",
    "campaign": "campaign.id, campaign.name",
    "ad_group": "ad_group.id, ad_group.name, campaign.id, campaign.name",
}

# level → status field (account has none).
GA_STATUS_FIELD = {
    "campaign": "campaign.status",
    "ad_group": "ad_group.status",
    "ad":       "ad_group_ad.status",
    "keyword":  "ad_group_criterion.status",
    "asset_group": "asset_group.status",
}

# level → dimension (id/name) SELECT fields.
GA_DIM_SELECT = {
    "account":  "customer.id, customer.descriptive_name",
    "campaign": "campaign.id, campaign.name",
    "ad_group": "ad_group.id, ad_group.name, campaign.id, campaign.name",
    "ad":       "ad_group_ad.ad.id, ad_group_ad.ad.name, ad_group.id, ad_group.name, campaign.id, campaign.name",
    "keyword":  "ad_group_criterion.criterion_id, ad_group_criterion.keyword.text, ad_group.id, ad_group.name, campaign.id, campaign.name",
    "asset_group": "asset_group.id, asset_group.name, campaign.id, campaign.name",
}

# Metrics to fetch — ADD one line here and it flows into BOTH the GAQL SELECT and
# the output. Format:  output_name: (gaql_field, transform)
#   transform: "raw" | "micros" (÷1,000,000) | "pct" (×100) | "round2"
# (ROAS is derived in code from cost + conversions_value.)
GA_METRICS = {
    "impressions":       ("metrics.impressions",        "raw"),
    "clicks":            ("metrics.clicks",             "raw"),
    "cost":              ("metrics.cost_micros",        "micros"),
    "conversions":       ("metrics.conversions",        "round2"),
    "conversions_value": ("metrics.conversions_value",  "round2"),
    "ctr_pct":           ("metrics.ctr",                "pct"),
    "avg_cpc":           ("metrics.average_cpc",        "micros"),
    "avg_cpm":           ("metrics.average_cpm",        "micros"),
    # Funnel efficiency — selectable at every entity level and compatible with
    # every segment, so they belong in the shared metric set. (Impression share
    # and quality score are NOT universally selectable — they have dedicated
    # tools: google_ads_get_impression_share / google_ads_get_quality_score.)
    "cost_per_conversion": ("metrics.cost_per_conversion",               "micros"),
    "conversion_rate_pct": ("metrics.conversions_from_interactions_rate", "pct"),
    # The denominator of Google's own conversion rate (conversions ÷
    # interactions) — selectable at every level, and what lets a pooled/
    # combined row restate the provider's rate rather than invent one.
    "interactions":        ("metrics.interactions",                       "raw"),
}

# SEARCH IMPRESSION SHARE — campaign level only. NOT in GA_METRICS: these are
# not selectable at ad/keyword-view levels nor with every segment, so they are
# added only to a plain campaign-level query (see _sync_get_insights). Values
# are provider ratios (0–1) shown ×100; never summed or averaged across rows.
GA_CAMPAIGN_IS_METRICS = {
    "search_impression_share":             "metrics.search_impression_share",
    "search_budget_lost_impression_share": "metrics.search_budget_lost_impression_share",
    "search_rank_lost_impression_share":   "metrics.search_rank_lost_impression_share",
}

# Metrics that SUM across rows when aggregating; the rest (ctr_pct/avg_cpc/avg_cpm/
# roas) are ratios recomputed from these after the sum.
# Metrics that SUM across rows when aggregating; the rest (ctr_pct/avg_cpc/avg_cpm/
# roas) are ratios recomputed from these after the sum.
GA_ADDITIVE_METRICS = ("impressions", "clicks", "cost", "conversions", "conversions_value",
                       "interactions", "video_views", "video_p25", "video_p50", "video_p75", "video_p100")

# VIDEO VIEWS — NOT in GA_METRICS. Google renamed metrics.video_views to
# metrics.video_trueview_views (API v20+; the old name no longer exists in the
# v26 client, so selecting it fails EVERY query). Exposed as "video_views" so
# callers (Planned vs Actual, Governance) keep one key across platforms. Added
# only to plain entity-level queries — never keyword_view / search terms /
# demographic views, where selectability isn't guaranteed. 6-sec bumpers and
# non-video ads report 0 (TrueView views only).
GA_VIDEO_METRICS = {"video_views": "metrics.video_trueview_views"}
# Quartile RATES (share of impressions watched to 25/50/75/100%). Returned as COUNTS
# (rate × impressions, per row) so they add up across days / campaigns like views do.
# Non-skippable and bumper ads report no TrueView views at all — "completed views"
# (video_p100) is their like-for-like "views".
GA_VIDEO_QUARTILES = {"video_p25": "metrics.video_quartile_p25_rate", "video_p50": "metrics.video_quartile_p50_rate",
                      "video_p75": "metrics.video_quartile_p75_rate", "video_p100": "metrics.video_quartile_p100_rate"}
GA_VIDEO_LEVELS = {"account", "campaign", "ad_group", "ad"}
GA_VIDEO_BREAKDOWNS = {None, "", "date", "week", "month", "quarter", "year", "day_of_week",
                       "device", "network", "ad_network_type"}

# Valid date_range presets for the reporting tools — the EXACT set GAQL's DURING
# operator accepts. NOTE: there is NO LAST_90_DAYS (Google rejects it with
# "Invalid date literal supplied for DURING operator"); for a 90-day (or any
# arbitrary) window pass an explicit 'YYYY-MM-DD to YYYY-MM-DD' range instead.
GA_DATE_RANGES = {
    "TODAY", "YESTERDAY",
    "LAST_7_DAYS", "LAST_14_DAYS", "LAST_30_DAYS",
    "LAST_BUSINESS_WEEK",
    "THIS_MONTH", "LAST_MONTH",
    "THIS_WEEK_SUN_TODAY", "THIS_WEEK_MON_TODAY",
    "LAST_WEEK_SUN_SAT", "LAST_WEEK_MON_SUN",
}

# PERFORMANCE MAX ASSET GROUPS — the metric set read at `asset_group` level.
# Only the additive BASES Governance derives every ratio from. Anything else in
# GA_METRICS is left out on purpose: one metric not selectable on a resource
# fails the whole GAQL query, and a field not selected must read as "not
# reported" downstream (—), never as a fabricated 0.
GA_ASSET_GROUP_METRICS = ("impressions", "clicks", "cost", "conversions", "conversions_value")

# ── Tree pages (google_ads_get_tree_page) ─────────────────────────────────────
# Statuses the tree lists — REMOVED is excluded, as google_ads_fetch_qc_details does.
TREE_LISTED_STATUSES = ("ENABLED", "PAUSED")
TREE_LEVELS = ("campaign", "ad_group", "ad")
TREE_PAGE_MAX_LIMIT = 200
TREE_PAGE_DEFAULT_LIMIT = 50
