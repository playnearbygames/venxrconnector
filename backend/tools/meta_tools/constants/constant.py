GRAPH_BASE = "https://graph.facebook.com/v21.0"
ME_ACCOUNTS_PATH = "me/accounts"

# Meta's cap on sub-requests in one Graph batch call; more is rejected outright.
META_BATCH_LIMIT = 50

# ── Insights segmentation vocabularies ────────────────────────────────────────
# `breakdowns` split the ROW by a dimension (one row per segment). `action_breakdowns`
# split the ACTIONS array WITHIN a row (same rows, actions sub-segmented). These are
# reference/allowlist sets for the two params — passed straight to the Graph API.
META_BREAKDOWNS = frozenset({
    "ad_extension_domain", "ad_extension_url", "ad_format_asset", "age", "app_id",
    "body_asset", "breakdown_ad_objective", "breakdown_reporting_ad_id",
    "call_to_action_asset", "coarse_conversion_value", "country", "description_asset",
    "device_platform", "comscore_market", "fidelity_type", "frequency_value", "gender",
    "hourly_stats_aggregated_by_advertiser_time_zone",
    "hourly_stats_aggregated_by_audience_time_zone", "hsid", "image_asset",
    "impression_device", "is_conversion_id_modeled", "landing_destination",
    "link_url_asset", "marketing_messages_btn_name", "mdsa_landing_destination",
    "media_asset_url", "media_creator", "media_destination_url", "media_format",
    "media_origin_url", "media_text_content", "mmm", "place_page_id",
    "platform_position", "postback_sequence_index", "product_id", "publisher_platform",
    "redownload", "region", "skan_campaign_id", "skan_conversion_id", "skan_version",
    "standard_event_content_type", "title_asset", "user_segment_key", "video_asset",
})
META_ACTION_BREAKDOWNS = frozenset({
    "action_canvas_component_name", "action_carousel_card_id", "action_carousel_card_name",
    "action_destination", "action_device", "action_reaction", "action_target_id",
    "action_type", "action_video_asset_id", "action_video_sound", "action_video_type",
    "conversion_destination", "is_business_ai_assisted", "matched_persona_id",
    "matched_persona_name", "signal_source_bucket", "standard_event_content_type",
})

INSIGHTS_FIELDS = (
    "campaign_id,adset_id,ad_id,campaign_name,adset_name,ad_name,account_currency,"
    "spend,impressions,clicks,"
    "ctr,cpc,cpm,reach,frequency,actions,action_values,"
    "cost_per_action_type,unique_clicks,unique_ctr,purchase_roas,"
    "inline_link_clicks,video_play_actions,video_thruplay_watched_actions,"
    "quality_ranking,engagement_rate_ranking,conversion_rate_ranking"
)

# Identity fields always included regardless of what the LLM requests.
# account_currency travels with every row so downstream can render money in the
# account's real currency (e.g. INR) instead of defaulting to $. On the insights
# edge the field is "account_currency" (the account node uses plain "currency").
# campaign_id/adset_id/ad_id are the parent-id counterparts of the *_name
# fields below — Meta's Insights edge supports requesting them directly (they
# don't come back automatically just because *_name does). Added so every
# insights row carries real ids for joining, not just display names — a row
# with only "campaign_name" is ambiguous if two campaigns share a name, and
# forces the caller back to a separate lookup just to get the id it needs.
INSIGHTS_IDENTITY_FIELDS = {
    "campaign_id", "adset_id", "ad_id",
    "campaign_name", "adset_name", "ad_name", "account_currency",
}

# Direct Meta API fields — fetched as-is
INSIGHTS_DIRECT_FIELDS = {
    "spend", "impressions", "clicks", "reach", "frequency",
    "ctr", "cpc", "cpm", "unique_clicks", "unique_ctr",
    "inline_link_clicks", "video_play_actions", "video_thruplay_watched_actions",
    "purchase_roas",
    "quality_ranking", "engagement_rate_ranking", "conversion_rate_ranking",
    "cost_per_action_type",
    "cost_per_inline_link_click",
    "cost_per_unique_click",
    "cost_per_thruplay",
    "inline_post_engagement",
    "instant_experience_clicks_to_open",
    "instant_experience_clicks_to_page",
    "outbound_clicks",
    "unique_outbound_clicks",
    "video_p25_watched_actions",
    "video_p50_watched_actions",
    "video_p75_watched_actions",
    "video_p100_watched_actions",
    "video_avg_time_watched_actions",
    "canvas_avg_view_time",
    "canvas_avg_view_percent",
    "actions",
    "action_values",
}

# Governance "+ Metric" fields — direct Insights fields, requested only when a
# caller names them (never part of the default INSIGHTS_FIELDS).
INSIGHTS_EXTRA_FIELDS = {
    "full_view_impressions", "full_view_reach", "estimated_ad_recallers",
    "unique_inline_link_clicks", "inline_post_engagement",
    "canvas_avg_view_time", "canvas_avg_view_percent",
    # Weight for the two Instant Experience averages on a Governance group row.
    "instant_experience_clicks_to_open",
    "outbound_clicks", "unique_outbound_clicks",
    "video_continuous_2_sec_watched_actions", "video_30_sec_watched_actions",
    "video_p25_watched_actions", "video_p50_watched_actions", "video_p75_watched_actions",
    "video_p95_watched_actions", "video_p100_watched_actions",
    "video_avg_time_watched_actions",
}
INSIGHTS_DIRECT_FIELDS = INSIGHTS_DIRECT_FIELDS | INSIGHTS_EXTRA_FIELDS

# Of those, the ones Meta returns as [{action_type, value}] arrays. Flattened
# to one number per row (each carries a single action type: video_view /
# outbound_click), the same way video_play_actions already is.
INSIGHTS_EXTRA_ARRAY_FIELDS = {
    "outbound_clicks", "unique_outbound_clicks",
    "video_continuous_2_sec_watched_actions", "video_30_sec_watched_actions",
    "video_p25_watched_actions", "video_p50_watched_actions", "video_p75_watched_actions",
    "video_p95_watched_actions", "video_p100_watched_actions",
    "video_avg_time_watched_actions",
}

# Raw arrays a caller may request by name (passed through untouched).
INSIGHTS_RAW_FIELDS = {"actions", "action_values"}

# Fields derived from the actions[] array — require fetching "actions"
INSIGHTS_ACTION_DERIVED_FIELDS = {
    "link_clicks", "landing_page_views", "purchases",
    "leads", "video_views", "post_engagements",
    "conversions", "page_likes", "adds_to_cart",
    "checkouts_initiated", "registrations_completed",
}

# Fields that require action_values[]
INSIGHTS_ACTION_VALUE_FIELDS = {"purchase_roas"}

# ── Scheduled times ──────────────────────────────────────────────────────────
# Meta reads a datetime carrying no offset as UTC. A sheet cell or a form field
# says "09:00" meaning the ad account's OWN clock — the one Ads Manager shows —
# so an unqualified value silently shifts by the account's offset. Live on an
# IST account 2026-10-13: sheet 2026-10-20 09:00 was stored as 14:30+0530, and
# 2026-10-31 18:30 rolled over into 1 Nov, so the date moved too.
#
# The same rule already guards Reach & Frequency flight windows in server.py
# (added 2026-08-28, where the shift made predictions unpriceable).

# A value already ending in an offset (+0530, +05:30) or Z — caller was explicit.
TZ_QUALIFIED_PATTERN = r"(?:Z|[+-]\d{2}:?\d{2})$"

# Every naive shape the rulebook and the chat flow are known to produce.
NAIVE_TIME_FORMATS = (
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%d",
)

# ── Tree pages (meta_get_tree_page) ───────────────────────────────────────────
# Campaign statuses the tree lists — the same set get_qc_details uses, so a paged
# picker and the full tree show the same campaigns. Ad sets and ads are NOT
# filtered, exactly as there: under a paused campaign their effective_status is
# CAMPAIGN_PAUSED, which a status list would silently drop.
TREE_CAMPAIGN_STATUSES = ["ACTIVE", "PAUSED", "ARCHIVED", "IN_PROCESS", "WITH_ISSUES"]
# Campaign effective_status values the tool's status_filter accepts.
TREE_FILTER_STATUSES = frozenset({"ACTIVE", "PAUSED", "DELETED", "ARCHIVED", "IN_PROCESS", "WITH_ISSUES"})
TREE_LEVELS = frozenset({"campaign", "adset", "ad"})
TREE_PAGE_DEFAULT_LIMIT = 50
TREE_PAGE_MAX_LIMIT = 200
# Child counts ride along as zero-row summaries, so a picker can say how many ad
# sets / ads a ticked-but-unopened row brings without reading them. Parents ride
# along on the child levels, so a search hit can be shown under its campaign.
_TREE_PARENT_CAMPAIGN = "campaign{id,name,status,effective_status,objective}"
TREE_FIELDS = {
    "campaign": ("id,name,status,effective_status,objective,"
                 "adsets.limit(0).summary(true),ads.limit(0).summary(true)"),
    "adset": ("id,name,status,effective_status,campaign_id,"
              f"{_TREE_PARENT_CAMPAIGN},ads.limit(0).summary(true)"),
    "ad": ("id,name,status,effective_status,adset_id,campaign_id,"
           f"{_TREE_PARENT_CAMPAIGN},adset{{id,name,status,effective_status}}"),
}
