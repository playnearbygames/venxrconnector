"""
Schema validation for Meta Ads API inputs.

All public functions return a list of error strings (empty list = valid).
Single-check helpers return Optional[str] (None = valid).
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Compatibility matrix: optimization_goal → allowed billing_events
# Source: Meta Marketing API docs
# ---------------------------------------------------------------------------
_GOAL_BILLING_COMPAT: dict[str, frozenset[str]] = {
    "LINK_CLICKS":              frozenset({"IMPRESSIONS", "LINK_CLICKS"}),
    "IMPRESSIONS":              frozenset({"IMPRESSIONS"}),
    "REACH":                    frozenset({"IMPRESSIONS"}),
    "LANDING_PAGE_VIEWS":       frozenset({"IMPRESSIONS"}),
    "VALUE":                    frozenset({"IMPRESSIONS"}),
    "VIDEO_VIEWS":              frozenset({"IMPRESSIONS"}),
    "TWO_SECOND_CONTINUOUS_VIDEO_VIEWS": frozenset({"IMPRESSIONS"}),
    "THRUPLAY":                 frozenset({"THRUPLAY", "IMPRESSIONS"}),  # THRUPLAY for R&F/reserved; IMPRESSIONS for auction
    "ENGAGED_USERS":            frozenset({"IMPRESSIONS"}),
    "APP_INSTALLS":             frozenset({"IMPRESSIONS"}),
    "CONVERSIONS":              frozenset({"IMPRESSIONS"}),
    "LEAD_GENERATION":          frozenset({"IMPRESSIONS"}),
    "QUALITY_LEAD":             frozenset({"IMPRESSIONS"}),
    "OFFSITE_CONVERSIONS":      frozenset({"IMPRESSIONS"}),
    "CONVERSATIONS":            frozenset({"IMPRESSIONS"}),
    "QUALITY_CALL":             frozenset({"IMPRESSIONS"}),
    "PAGE_LIKES":               frozenset({"IMPRESSIONS"}),
    "POST_ENGAGEMENT":          frozenset({"IMPRESSIONS"}),
    "REPLIES":                  frozenset({"IMPRESSIONS"}),
    "DERIVED_EVENTS":           frozenset({"IMPRESSIONS"}),
    "VISIT_INSTAGRAM_PROFILE":      frozenset({"IMPRESSIONS"}),
    "PROFILE_AND_PAGE_ENGAGEMENT":  frozenset({"IMPRESSIONS"}),
}

# ---------------------------------------------------------------------------
# Compatibility matrix: campaign objective → allowed optimization_goals
# Source: Meta Marketing API docs (v17+)
# ---------------------------------------------------------------------------
_OBJECTIVE_GOAL_COMPAT: dict[str, frozenset[str]] = {
    "OUTCOME_AWARENESS": frozenset({
        "REACH", "IMPRESSIONS", "VIDEO_VIEWS", "THRUPLAY",
        "ENGAGED_USERS", "VISIT_INSTAGRAM_PROFILE",
        # Meta accepts these under Awareness (verified live in Ads Manager) but
        # they were missing here, so the local pre-check wrongly rejected
        # combinations Meta's API allows.
        "TWO_SECOND_CONTINUOUS_VIDEO_VIEWS",
        "AD_RECALL_LIFT",
    }),
    "OUTCOME_TRAFFIC": frozenset({
        "LINK_CLICKS", "LANDING_PAGE_VIEWS", "IMPRESSIONS", "REACH", "CONVERSIONS",
        # Present in the rulebook's OUTCOME_TRAFFIC valid_optimization_goals but
        # missing here, so the local pre-check wrongly rejected verified paths
        # (caught by the combination test harness). Aligning the tool to the
        # rulebook; Meta remains the final arbiter.
        "CONVERSATIONS", "QUALITY_CALL", "PROFILE_VISIT",
    }),
    "OUTCOME_ENGAGEMENT": frozenset({
        "ENGAGED_USERS", "VIDEO_VIEWS", "TWO_SECOND_CONTINUOUS_VIDEO_VIEWS", "THRUPLAY",
        "LINK_CLICKS", "IMPRESSIONS", "REPLIES", "VISIT_INSTAGRAM_PROFILE",
        # Destination-type specific goals
        "CONVERSATIONS", "LEAD_GENERATION", "POST_ENGAGEMENT",
        "PAGE_LIKES", "EVENT_RESPONSES", "PROFILE_VISIT",
        "REMINDERS_SET", "REACH", "LANDING_PAGE_VIEWS",
        "OFFSITE_CONVERSIONS",
        # Instagram or Facebook conversion location
        "PROFILE_AND_PAGE_ENGAGEMENT",
        # Calls conversion location (destination_type=PHONE_CALL)
        "QUALITY_CALL", "MEANINGFUL_CALL_ATTEMPT",
    }),
    "OUTCOME_APP_PROMOTION": frozenset({
        "APP_INSTALLS", "CONVERSIONS", "DERIVED_EVENTS",
        "LINK_CLICKS", "REACH", "IMPRESSIONS",
    }),
    "OUTCOME_LEADS": frozenset({
        "LEAD_GENERATION", "QUALITY_LEAD", "CONVERSIONS",
        "LINK_CLICKS", "LANDING_PAGE_VIEWS", "IMPRESSIONS",
        # REACH is valid for Leads on specific conversion locations (WEBSITE /
        # destination omitted) — confirmed against Ads Manager. The local pre-check
        # was wrongly rejecting it as goal↔objective incompatible.
        "REACH",
        # Calls / messaging goals (matched to adset.json objective_optimization_config)
        "QUALITY_CALL", "MEANINGFUL_CALL_ATTEMPT", "CONVERSATIONS", "OFFSITE_CONVERSIONS",
    }),
    "OUTCOME_SALES": frozenset({
        "CONVERSIONS", "OFFSITE_CONVERSIONS", "VALUE", "LINK_CLICKS", "IMPRESSIONS", "REACH",
        # LANDING_PAGE_VIEWS is offered under Sales on the Website conversion
        # location — confirmed against Ads Manager. The local pre-check wrongly
        # rejected it as goal↔objective incompatible.
        "LANDING_PAGE_VIEWS",
        # Message-destinations sales goals (destination_type=MESSENGER/WhatsApp/etc.)
        "CONVERSATIONS",
        # Calls conversion location (destination_type=PHONE_CALL)
        "QUALITY_CALL",
    }),
    # Legacy objectives (still accepted by Meta API)
    "LINK_CLICKS":      frozenset({"LINK_CLICKS", "LANDING_PAGE_VIEWS", "IMPRESSIONS"}),
    "VIDEO_VIEWS":      frozenset({"VIDEO_VIEWS", "THRUPLAY", "IMPRESSIONS"}),
    "POST_ENGAGEMENT":  frozenset({"POST_ENGAGEMENT", "IMPRESSIONS", "LINK_CLICKS"}),
    "PAGE_LIKES":       frozenset({"PAGE_LIKES", "IMPRESSIONS"}),
    "APP_INSTALLS":     frozenset({"APP_INSTALLS", "CONVERSIONS", "DERIVED_EVENTS"}),
    "CONVERSIONS":      frozenset({"CONVERSIONS", "OFFSITE_CONVERSIONS", "IMPRESSIONS", "LINK_CLICKS"}),
    "LEAD_GENERATION":  frozenset({"LEAD_GENERATION", "CONVERSIONS", "IMPRESSIONS"}),
    "REACH":            frozenset({"REACH", "IMPRESSIONS", "VIDEO_VIEWS", "THRUPLAY"}),
    "BRAND_AWARENESS":  frozenset({"REACH", "IMPRESSIONS", "VIDEO_VIEWS", "THRUPLAY"}),
}

# promoted_object field requirements per optimization_goal
# "all" = all listed fields are required
# "any" = at least one group of fields is required
_PROMOTED_OBJECT_RULES: dict[str, dict] = {
    "APP_INSTALLS": {
        "all": ["application_id", "object_store_url"],
    },
    "DERIVED_EVENTS": {
        "all": ["application_id", "object_store_url"],
    },
    "CONVERSIONS": {
        "any": [["pixel_id"], ["application_id"], ["custom_conversion_id"]],
    },
    # A custom conversion carries its own pixel, so it stands in for pixel_id —
    # and may NOT be sent with one (see _normalise_custom_conversion).
    # application_id is the app route — accepted without a pixel, and what makes
    # Ads Manager show the Deep link box.
    # A catalog ad set tracks through the catalog's own event source: Meta holds
    # live catalog ad sets with only {product_set_id, custom_event_type} and no
    # pixel (120246924368800582, 120246549099150582, read 2026-10-28), and the
    # rulebook builds them that way — demanding a pixel blocked their copies here.
    "OFFSITE_CONVERSIONS": {
        "any": [["pixel_id"], ["custom_conversion_id"], ["application_id"],
                ["product_set_id", "custom_event_type"]],
    },
    "VALUE": {
        "any": [["pixel_id"], ["custom_conversion_id"]],
    },
    "PAGE_LIKES": {
        "all": ["page_id"],
    },
    "POST_ENGAGEMENT": {
        "all": ["page_id"],
    },
    "VISIT_INSTAGRAM_PROFILE": {
        "all": ["page_id"],
    },
    "PROFILE_AND_PAGE_ENGAGEMENT": {
        "all": ["page_id"],
    },
    # Messaging ads (Messenger / IG Direct / WhatsApp) — the conversation has to land on a Page
    "CONVERSATIONS": {
        "all": ["page_id"],
    },
    "LEAD_GENERATION": {
        "all": ["page_id"],
    },
    "QUALITY_LEAD": {
        "all": ["page_id"],
    },
}

# Goals Meta accepts with NO promoted_object at all (live-verified 2026-09-24 on
# act_1231674460719224, execution_options ["validate_only"]: an ad set at each of
# these with the key omitted was ACCEPTED, while LEAD_GENERATION answered "Please
# select a promoted object for your ad set." and OFFSITE_CONVERSIONS was refused
# without its pixel). Meta also never REPORTS a promoted_object for them, so a
# copied ad set had nothing to fill the key with and failed at CREATE after
# passing validation.
#
# They stay in _PROMOTED_OBJECT_RULES on purpose. That table is read by four
# other paths — coerce_promoted_object derives the key for a bare id from it,
# prune_promoted_object breaks the page/pixel tie through _goal_prefers(), and
# the numeric-id and unresolved-name guards return early for any goal it does
# not know. Deleting the rows would silently change all of them (a click-to-
# Messenger ad set would ship its pixel and DROP the Page). So only the REQUIRED
# check is excused, here.
#
# Mirrors the rulebook's promoted_object_optional_goals, where the same goals
# stay in promoted_object_by_goal so the field still narrows and only
# _promoted_required excludes them. The two services must stay in step.
_OPTIONAL_PROMOTED_OBJECT_GOALS = frozenset({
    "PAGE_LIKES", "POST_ENGAGEMENT", "CONVERSATIONS",
})

# promoted_object requirements that apply to ALL goals under certain campaign objectives
# regardless of the specific optimization_goal chosen
_OBJECTIVE_PROMOTED_OBJECT_RULES: dict[str, dict] = {
    "OUTCOME_APP_PROMOTION": {
        "required_fields": ["application_id", "object_store_url"],
        "message": (
            "OUTCOME_APP_PROMOTION campaigns require promoted_object with "
            "'application_id' and 'object_store_url' for all optimization goals. "
            "Provide promoted_object={\"application_id\": \"<app_id>\", \"object_store_url\": \"<store_url>\"}."
        ),
    },
}

_VALID_PUBLISHER_PLATFORMS = frozenset({
    "facebook", "instagram", "threads", "messenger", "audience_network",
    # Click-to-WhatsApp ad sets really do run on a `whatsapp` publisher platform
    # and Meta both accepts and REPORTS it (live 2026-09-22: publisher_platforms
    # [facebook, instagram, whatsapp] drew the same answer as without it, never
    # an invalid-platform complaint; a real ad set read back carrying it).
    "whatsapp",
})
_VALID_FACEBOOK_POSITIONS = frozenset({
    "feed", "right_hand_column", "instant_article", "marketplace",
    "story", "search", "instream_video",
    "facebook_stories", "reels",
    # Write-side long forms confirmed against Meta's targeting spec — the UI
    # offers these for reservation ad sets (our validator was stricter than Meta).
    "profile_feed", "facebook_reels", "facebook_reels_overlay", "notification",
})
# `video_feeds` is NOT here on purpose. Meta rejects it on v21 with "Facebook
# video feeds placement is deprecated for this API version and cannot be
# selected" (live 2026-09-15) — even though the current Placement Targeting doc
# still lists it, because that doc describes the LATEST version and we call
# v21.0. Take the API's word over the reference when they disagree.
_VALID_INSTAGRAM_POSITIONS = frozenset({
    "stream", "story", "explore", "reels",
    "explore_home", "ig_search", "profile_feed", "profile_reels",
})
# Threads rides on Instagram: Meta requires instagram `stream` alongside it.
_VALID_THREADS_POSITIONS = frozenset({"threads_stream"})
_VALID_AUDIENCE_NETWORK_POSITIONS = frozenset({
    # For RESERVED Awareness only 'classic' is offered (rewarded/instream are
    # auction/video features), but accept the global enum so validation isn't
    # the blocker — the prediction layer restricts to what reservation allows.
    "classic", "instream_video", "rewarded_video",
})
_VALID_DEVICE_PLATFORMS = frozenset({"mobile", "desktop"})
_VALID_DISTANCE_UNITS = frozenset({"kilometer", "mile"})

# ---------------------------------------------------------------------------
# Entity-level enums (objective / status / optimization goal / CTA / …).
# Single source of truth for the value sets server.py validates against via
# _check_enum. Kept here alongside the placement enums above so all valid-value
# sets live in one module; server.py imports these by name.
# ---------------------------------------------------------------------------
_VALID_OBJECTIVES = frozenset({
    "OUTCOME_AWARENESS", "OUTCOME_TRAFFIC", "OUTCOME_ENGAGEMENT",
    "OUTCOME_LEADS", "OUTCOME_SALES", "OUTCOME_APP_PROMOTION",
})
# Product Catalog verticals. LOWERCASE — live-verified 2026-08-11: "COMMERCE" is
# rejected ("Param vertical must be one of {activities, adoptable_pets, …}"),
# only the lowercase forms are accepted. Omitting vertical entirely also works
# and Meta defaults it to `commerce`, but we send it explicitly so the created
# catalog's type is never implicit.
_VALID_CATALOG_VERTICALS = frozenset({
    "activities", "adoptable_pets", "apps_and_software",
    "articles_and_publications", "automotive_models", "avatar", "commerce",
    "destinations", "flights", "generic", "home_listings", "hotels", "jobs",
    "local_service_businesses", "location_based_items", "media_titles",
    "offer_items", "services", "offline_commerce", "test_vertical",
    "transactable_items", "vehicle_offers", "vehicles",
})
_VALID_DESTINATION_TYPES = frozenset({
    # Engagement — on-content types
    "ON_POST", "ON_EVENT", "ON_VIDEO", "ON_PAGE", "ON_REMINDER",
    "INSTAGRAM_PROFILE", "INSTAGRAM_PROFILE_AND_FACEBOOK_PAGE", "FACEBOOK_PAGE",
    # (FACEBOOK_PAGE is in the rulebook's destination enum and used by a verified
    #  OUTCOME_TRAFFIC PROFILE_VISIT path, but was missing here → the local
    #  pre-check wrongly rejected it. Added to match the rulebook.)
    # Engagement / Traffic — messaging (single channel)
    "MESSENGER", "WHATSAPP", "INSTAGRAM_DIRECT",
    # Engagement — messaging combos (manual multi-channel)
    "MESSAGING_INSTAGRAM_DIRECT_MESSENGER",
    "MESSAGING_MESSENGER_WHATSAPP",
    "MESSAGING_INSTAGRAM_DIRECT_WHATSAPP",
    "MESSAGING_INSTAGRAM_DIRECT_MESSENGER_WHATSAPP",
    # Engagement — other
    "PHONE_CALL",
    # Traffic / general
    "WEBSITE", "APP", "UNDEFINED",
    "INSTAGRAM_LIVE",      # Sales "Instagram live video" — enum accepted live 2026-10-05
    # The only real "Multiple" enum; WEBSITE_AND_APP / _STORE_VISIT are disproven
    # (Meta rejects them, 2026-10-01) and the rulebook routes those instead.
    "WEBSITE_AND_PHONE_CALL",
    # Leads — instant-form / lead conversion locations, from the rulebook's
    # verified OUTCOME_LEADS paths. The local pre-check was missing them, so
    # LEAD_GENERATION / QUALITY_LEAD / OFFSITE_CONVERSIONS paths using these were
    # wrongly rejected before reaching Meta. Added to match the rulebook.
    "ON_AD",                    # native Instant form (form opens on the ad)
    "WEBSITE_AND_LEAD_FORM",    # combo: website + instant form
    "LEAD_FROM_IG_DIRECT",      # leads via Instagram Direct
    "LEAD_FORM_MESSENGER",      # lead form inside Messenger
})
_VALID_CAMPAIGN_STATUSES = frozenset({"ACTIVE", "PAUSED"})
_VALID_ADSET_STATUSES = frozenset({"ACTIVE", "PAUSED", "DELETED", "ARCHIVED"})
_VALID_AD_STATUSES = frozenset({"ACTIVE", "PAUSED", "DELETED", "ARCHIVED"})
_VALID_OPTIMIZATION_GOALS = frozenset({
    "LINK_CLICKS", "IMPRESSIONS", "REACH", "LANDING_PAGE_VIEWS",
    "VIDEO_VIEWS", "TWO_SECOND_CONTINUOUS_VIDEO_VIEWS",
    "ENGAGED_USERS", "APP_INSTALLS", "CONVERSIONS",
    "LEAD_GENERATION", "QUALITY_LEAD", "OFFSITE_CONVERSIONS",
    "PAGE_LIKES", "POST_ENGAGEMENT", "THRUPLAY", "REPLIES",
    "DERIVED_EVENTS", "VISIT_INSTAGRAM_PROFILE", "PROFILE_AND_PAGE_ENGAGEMENT",
    "AD_RECALL_LIFT",
    # Messaging / Engagement goals
    "CONVERSATIONS", "PROFILE_VISIT", "EVENT_RESPONSES",
    "REMINDERS_SET", "QUALITY_CALL", "MEANINGFUL_CALL_ATTEMPT",
})
_VALID_BILLING_EVENTS = frozenset({"IMPRESSIONS", "LINK_CLICKS", "THRUPLAY"})
_VALID_BID_STRATEGIES = frozenset({
    "LOWEST_COST_WITHOUT_CAP",
    "LOWEST_COST_WITH_BID_CAP",
    "COST_CAP",
    "LOWEST_COST_WITH_MIN_ROAS",
})

_VALID_CTA_TYPES = frozenset({
    "LEARN_MORE", "SHOP_NOW", "SIGN_UP", "BOOK_NOW", "DOWNLOAD",
    "GET_OFFER", "CONTACT_US", "SUBSCRIBE", "APPLY_NOW", "GET_QUOTE",
    "WATCH_MORE", "OPEN_LINK", "NO_BUTTON",
    # Messaging CTAs (click-to-message ads)
    "MESSAGE_PAGE", "WHATSAPP_MESSAGE", "INSTAGRAM_MESSAGE",
    # Call CTA (click-to-call ads — destination_type=PHONE_CALL)
    "CALL_NOW",
    # Event Response ads (destination_type=ON_EVENT) REQUIRE this CTA
    "EVENT_RSVP",
    # Profile/details CTAs offered by the rulebook enum
    "SEE_DETAILS", "VISIT_PROFILE", "VIEW_INSTAGRAM_PROFILE",
})
_VALID_INSIGHTS_LEVELS = frozenset({"account", "campaign", "adset", "ad"})
_VALID_BUDGET_VALUE_TYPES = frozenset({"ABSOLUTE", "MULTIPLIER"})
_VALID_DEMOGRAPHIC_CLASSES = frozenset({
    "demographics", "life_events", "industries", "income",
    "family_statuses", "user_device", "user_os",
})
_VALID_STATUS_FILTERS = frozenset({"", "ACTIVE", "PAUSED", "DELETED", "ARCHIVED"})
_VALID_LOCATION_TYPES = frozenset({"country", "region", "city", "zip", "geo_market"})
_VALID_INSIGHTS_PRESETS = frozenset({
    # Short windows
    "today", "yesterday", "last_3d", "last_7d", "last_14d", "last_28d",
    "last_30d", "last_90d",
    # Week presets
    "this_week_mon_today", "this_week_sun_today",
    "last_week_mon_sun", "last_week_sun_sat",
    # Month/Quarter/Year presets
    "this_month", "last_month",
    "this_quarter", "last_quarter",
    "this_year", "last_year",
    # Special
    "maximum", "data_maximum",
})

# ISO 3166-1 alpha-2 pattern
_COUNTRY_CODE_RE = re.compile(r"^[A-Z]{2}$")


# ---------------------------------------------------------------------------
# Targeting spec validation
# ---------------------------------------------------------------------------

def validate_targeting(targeting: dict) -> list[str]:
    """
    Validate a Meta ad set targeting spec.
    Returns a list of error strings. Empty list = valid.
    """
    errors: list[str] = []

    if not isinstance(targeting, dict):
        return ["targeting must be a dict"]

    # ── Geo locations ──────────────────────────────────────────────────────
    geo = targeting.get("geo_locations")
    if geo is not None:
        if not isinstance(geo, dict):
            errors.append("targeting.geo_locations must be a dict")
        else:
            countries = geo.get("countries", [])
            if not isinstance(countries, list):
                errors.append("targeting.geo_locations.countries must be a list")
            else:
                for c in countries:
                    if not isinstance(c, str) or not _COUNTRY_CODE_RE.match(c):
                        errors.append(
                            f"targeting.geo_locations.countries: '{c}' must be a 2-letter "
                            "uppercase ISO country code (e.g. 'IN', 'US', 'GB')"
                        )

            regions = geo.get("regions", [])
            for i, r in enumerate(regions):
                if not isinstance(r, dict) or "key" not in r:
                    errors.append(
                        f"targeting.geo_locations.regions[{i}] must be a dict with 'key' field"
                    )

            cities = geo.get("cities", [])
            for i, c in enumerate(cities):
                if not isinstance(c, dict) or "key" not in c:
                    errors.append(
                        f"targeting.geo_locations.cities[{i}] must be a dict with 'key' field"
                    )
                elif "radius" in c:
                    if not isinstance(c["radius"], (int, float)) or c["radius"] <= 0:
                        errors.append(
                            f"targeting.geo_locations.cities[{i}].radius must be a positive number"
                        )
                    if c.get("distance_unit") not in _VALID_DISTANCE_UNITS:
                        errors.append(
                            f"targeting.geo_locations.cities[{i}].distance_unit must be "
                            f"'kilometer' or 'mile'"
                        )

    # ── Age range ──────────────────────────────────────────────────────────
    age_min = targeting.get("age_min")
    age_max = targeting.get("age_max")

    if age_min is not None:
        if not isinstance(age_min, int) or not (13 <= age_min <= 65):
            errors.append(
                f"targeting.age_min must be an integer between 13 and 65, got {age_min!r}"
            )
    if age_max is not None:
        if not isinstance(age_max, int) or not (13 <= age_max <= 65):
            errors.append(
                f"targeting.age_max must be an integer between 13 and 65, got {age_max!r}"
            )
    if (
        isinstance(age_min, int)
        and isinstance(age_max, int)
        and age_min > age_max
    ):
        errors.append(
            f"targeting.age_min ({age_min}) cannot be greater than age_max ({age_max})"
        )

    # ── Genders ────────────────────────────────────────────────────────────
    genders = targeting.get("genders")
    if genders is not None:
        if not isinstance(genders, list):
            errors.append(
                "targeting.genders must be a list — e.g. [1, 2] for all, [1] for male, [2] for female"
            )
        else:
            for g in genders:
                if g not in (1, 2):
                    errors.append(
                        f"targeting.genders: invalid value {g!r} — use 1 (male) or 2 (female)"
                    )

    # ── Publisher platforms ────────────────────────────────────────────────
    pub_platforms = targeting.get("publisher_platforms")
    if pub_platforms is not None:
        if not isinstance(pub_platforms, list):
            errors.append("targeting.publisher_platforms must be a list")
        else:
            for p in pub_platforms:
                if p not in _VALID_PUBLISHER_PLATFORMS:
                    errors.append(
                        f"targeting.publisher_platforms: '{p}' is invalid — "
                        f"valid values: {sorted(_VALID_PUBLISHER_PLATFORMS)}"
                    )

    # ── Facebook positions ─────────────────────────────────────────────────
    fb_positions = targeting.get("facebook_positions")
    if fb_positions is not None:
        if not isinstance(fb_positions, list):
            errors.append("targeting.facebook_positions must be a list")
        else:
            for p in fb_positions:
                if p not in _VALID_FACEBOOK_POSITIONS:
                    errors.append(
                        f"targeting.facebook_positions: '{p}' is invalid — "
                        f"valid values: {sorted(_VALID_FACEBOOK_POSITIONS)}"
                    )
        if pub_platforms and "facebook" not in pub_platforms:
            errors.append(
                "targeting.facebook_positions is set but 'facebook' is not in publisher_platforms"
            )

    # ── Instagram positions ────────────────────────────────────────────────
    ig_positions = targeting.get("instagram_positions")
    if ig_positions is not None:
        if not isinstance(ig_positions, list):
            errors.append("targeting.instagram_positions must be a list")
        else:
            for p in ig_positions:
                if p not in _VALID_INSTAGRAM_POSITIONS:
                    errors.append(
                        f"targeting.instagram_positions: '{p}' is invalid — "
                        f"valid values: {sorted(_VALID_INSTAGRAM_POSITIONS)}"
                    )
        if pub_platforms and "instagram" not in pub_platforms:
            errors.append(
                "targeting.instagram_positions is set but 'instagram' is not in publisher_platforms"
            )

    # ── Threads positions ──────────────────────────────────────────────────
    th_positions = targeting.get("threads_positions")
    if th_positions is not None:
        if not isinstance(th_positions, list):
            errors.append("targeting.threads_positions must be a list")
        else:
            for p in th_positions:
                if p not in _VALID_THREADS_POSITIONS:
                    errors.append(
                        f"targeting.threads_positions: '{p}' is invalid — "
                        f"valid values: {sorted(_VALID_THREADS_POSITIONS)}"
                    )
        if pub_platforms and "threads" not in pub_platforms:
            errors.append(
                "targeting.threads_positions is set but 'threads' is not in publisher_platforms"
            )
        # Meta's own constraint, worth saying here rather than as a Graph reject.
        if ig_positions is not None and "stream" not in (ig_positions or []):
            errors.append(
                "targeting.threads_positions needs the Instagram 'stream' "
                "placement selected as well"
            )

    # ── Audience Network positions ─────────────────────────────────────────
    an_positions = targeting.get("audience_network_positions")
    if an_positions is not None:
        if not isinstance(an_positions, list):
            errors.append("targeting.audience_network_positions must be a list")
        else:
            for p in an_positions:
                if p not in _VALID_AUDIENCE_NETWORK_POSITIONS:
                    errors.append(
                        f"targeting.audience_network_positions: '{p}' is invalid — "
                        f"valid values: {sorted(_VALID_AUDIENCE_NETWORK_POSITIONS)}"
                    )
        if pub_platforms and "audience_network" not in pub_platforms:
            errors.append(
                "targeting.audience_network_positions is set but 'audience_network' is not in publisher_platforms"
            )

    # ── Device platforms ───────────────────────────────────────────────────
    device_platforms = targeting.get("device_platforms")
    if device_platforms is not None:
        if not isinstance(device_platforms, list):
            errors.append("targeting.device_platforms must be a list")
        else:
            for d in device_platforms:
                if d not in _VALID_DEVICE_PLATFORMS:
                    errors.append(
                        f"targeting.device_platforms: '{d}' is invalid — use 'mobile' or 'desktop'"
                    )

    # ── Interests ──────────────────────────────────────────────────────────
    interests = targeting.get("interests") or targeting.get("flexible_spec")
    if interests is not None and not isinstance(interests, list):
        errors.append("targeting.interests must be a list of interest dicts")

    return errors


# ---------------------------------------------------------------------------
# Optimization goal ↔ billing event compatibility
# ---------------------------------------------------------------------------

def validate_goal_billing_compat(optimization_goal: str, billing_event: str) -> str | None:
    """Returns error message or None if compatible."""
    allowed = _GOAL_BILLING_COMPAT.get(optimization_goal)
    if allowed is None:
        return None  # unknown goal — let Meta validate it
    if billing_event not in allowed:
        allowed_str = " or ".join(f"'{b}'" for b in sorted(allowed))
        return (
            f"billing_event '{billing_event}' is not compatible with "
            f"optimization_goal '{optimization_goal}' — use {allowed_str}"
        )
    return None


def validate_objective_goal_compat(campaign_objective: str, optimization_goal: str) -> str | None:
    """Returns error message or None if compatible."""
    allowed = _OBJECTIVE_GOAL_COMPAT.get(campaign_objective)
    if allowed is None:
        return None  # unknown objective — let Meta validate it
    if optimization_goal not in allowed:
        allowed_str = ", ".join(sorted(allowed))
        return (
            f"optimization_goal '{optimization_goal}' is not compatible with "
            f"campaign objective '{campaign_objective}'. "
            f"Allowed goals for this campaign: {allowed_str}"
        )
    return None


# ---------------------------------------------------------------------------
# promoted_object requirements
# ---------------------------------------------------------------------------

# Sent WITH custom_conversion_id, each of these makes Meta answer "Promoted
# Object Invalid; ... invalid combination of parameters" (live 2026-09-16). The
# custom conversion already names its own pixel and event.
_CUSTOM_CONVERSION_EXCLUDES = ("pixel_id", "custom_event_type", "custom_event_str")


def normalise_custom_conversion(promoted_object: Any) -> Any:
    """Drop the keys Meta refuses alongside `custom_conversion_id`."""
    if not isinstance(promoted_object, dict):
        return promoted_object
    if not promoted_object.get("custom_conversion_id"):
        return promoted_object
    dropped = [k for k in _CUSTOM_CONVERSION_EXCLUDES if k in promoted_object]
    if not dropped:
        return promoted_object
    logger.info("promoted_object: custom_conversion_id present — dropping %s",
                ", ".join(dropped))
    return {k: v for k, v in promoted_object.items()
            if k not in _CUSTOM_CONVERSION_EXCLUDES}


def coerce_promoted_object(
    optimization_goal: str, promoted_object: Any,
) -> tuple[dict | None, str | None]:
    """Accept what callers actually send for `promoted_object`; return (value, error).

    Meta's field is an object, but the two shapes that arrive here are not:

      * a JSON **string** — `'{"page_id": "123"}'` — the usual artefact of a tool
        call whose arguments were serialised once too often;
      * a **bare id** — `'639847262548270'` — which is what a spreadsheet cell or
        a rulebook `type: id` field holds. The sheet stores the id; which KEY it
        belongs under is a property of the optimization goal, not of the cell.

    Both used to die in the tool SIGNATURE, before any of this file ran, as
    `1 validation error ... Input should be a valid dictionary`. That message
    names pydantic's expectation and not the caller's mistake, and on the bulk
    lane it lands in a spreadsheet cell where nobody can act on it.

    The key for a bare id is looked up in `_PROMOTED_OBJECT_RULES`, so it is
    derived from the same table that then validates it — never guessed. Only an
    UNAMBIGUOUS goal is wrapped: one required field, one answer. A goal that
    needs two fields (APP_INSTALLS) or offers a choice (CONVERSIONS) cannot be
    reconstructed from one scalar, and says so instead.
    """
    if promoted_object is None or promoted_object == "":
        return None, None
    if isinstance(promoted_object, dict):
        return normalise_custom_conversion(promoted_object), None

    if not isinstance(promoted_object, str):
        return None, (
            f"promoted_object must be an object like {{\"page_id\": \"123\"}}, "
            f"not {type(promoted_object).__name__}."
        )

    raw = promoted_object.strip()
    if raw.startswith("{"):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            return None, f"promoted_object looks like JSON but did not parse: {exc}."
        if not isinstance(parsed, dict):
            return None, "promoted_object parsed to a {}, not an object.".format(
                type(parsed).__name__)
        return parsed, None

    goal = (optimization_goal or "").upper()
    rule = _PROMOTED_OBJECT_RULES.get(goal)
    if rule is None:
        return None, (
            f"promoted_object was given as a bare id ('{raw}') but optimization_goal "
            f"'{optimization_goal}' has no known promoted_object shape — it may not "
            f"need one. Send the object itself if it does."
        )

    fields = rule.get("all") or []
    if len(fields) == 1:
        return {fields[0]: raw}, None

    if fields:
        return None, (
            f"optimization_goal '{goal}' needs promoted_object with {fields}, so the "
            f"bare id '{raw}' is not enough to build it. Send the object itself."
        )

    choices = [g[0] for g in rule.get("any", []) if g]
    return None, (
        f"optimization_goal '{goal}' accepts promoted_object with any of "
        f"{choices}, so a bare id ('{raw}') is ambiguous. Send the object itself, "
        f"e.g. {{\"{choices[0]}\": \"{raw}\"}}."
    )


def coerce_dict_arg(name: str, value: Any) -> tuple[dict | None, str | None]:
    """Same JSON-string tolerance for the other object-shaped arguments.

    No key inference here — unlike promoted_object there is no table saying what
    a bare scalar would mean, so anything that is not a dict or a JSON object is
    an error with the argument NAMED, which the pydantic message never did.
    """
    if value is None or value == "":
        return None, None
    if isinstance(value, dict):
        return value, None
    if isinstance(value, str) and value.strip().startswith("{"):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as exc:
            return None, f"{name} looks like JSON but did not parse: {exc}."
        if isinstance(parsed, dict):
            return parsed, None
    return None, f"{name} must be an object, not {type(value).__name__} ({value!r})."


# promoted_object keys Meta ADDS on read-back but REJECTS on create. An ad set
# copied from a live one carries them straight back in, so they are stripped
# here rather than at any one caller. `smart_pse_enabled` was on all 500 ad sets
# read from act_309731957 regardless of shape — it is Meta's own annotation.
_PROMOTED_OBJECT_READ_ONLY = ("smart_pse_enabled",)

# Keys that cannot travel with `custom_conversion_id`. A saved Custom Conversion
# already encodes its own pixel and rule, and Meta rejects the pair outright.
_CUSTOM_CONVERSION_EXCLUDES = ("pixel_id", "custom_event_type",
                               "custom_event_str", "pixel_rule")


def _goal_prefers(optimization_goal: str, key: str) -> bool:
    """Does this goal's own requirement name `key`? Drives the page/pixel tie-break."""
    rule = _PROMOTED_OBJECT_RULES.get(optimization_goal) or {}
    if key in (rule.get("all") or []):
        return True
    return any(key in group for group in (rule.get("any") or []))


def prune_promoted_object(optimization_goal: str,
                          promoted_object: dict | None) -> tuple[dict | None, list[str]]:
    """Drop promoted_object keys Meta will reject in combination. Returns (obj, notes).

    Every rule below is a live create against act_309731957 on 2026-09-17, not a
    reading of the docs — Meta's own errors for these are actively misleading
    ("promoted_object[page_id] must be a valid page ID" for a page id that is
    both real and promotable, "invalid combination of parameters" with no hint
    which two):

      custom_conversion_id alone .................... CREATED
      custom_conversion_id + pixel_id ............... REJECTED
      custom_conversion_id + custom_event_type ...... REJECTED
      custom_conversion_id + page_id ................ CREATED
      page_id alone / + custom_event_type[+_str] .... CREATED
      pixel_id + custom_event_type [+ _str] ......... CREATED
      page_id + pixel_id ............................ REJECTED
      page_id + pixel_id + lead_ads_form_event_
        source_type ................................. CREATED

    That last line is why this prunes rather than rejects: page_id and pixel_id
    together are legal ONLY as a CRM-qualified-lead ad set, which the presence of
    `lead_ads_form_event_source_type` is what declares. Absent that key the pair
    is simply a copy artefact — Meta hands back a page_id on pixel-optimised lead
    ad sets that were never created with one (5 such ad sets in that account) —
    so the goal's own requirement decides which half survives.
    """
    if not isinstance(promoted_object, dict) or not promoted_object:
        return promoted_object, []

    po = dict(promoted_object)
    notes: list[str] = []

    def drop(key: str, why: str) -> None:
        if po.pop(key, None) is not None:
            notes.append(f"{key} ({why})")

    for key in _PROMOTED_OBJECT_READ_ONLY:
        drop(key, "read-back only, not a create parameter")

    if po.get("custom_conversion_id"):
        for key in _CUSTOM_CONVERSION_EXCLUDES:
            drop(key, "cannot travel with custom_conversion_id")

    # The CRM marker is what makes page_id + pixel_id legal; it is meaningless on
    # its own, and Meta rejects ads_signal_source_type without it.
    if not po.get("lead_ads_form_event_source_type"):
        drop("ads_signal_source_type", "needs lead_ads_form_event_source_type")
        if po.get("page_id") and po.get("pixel_id"):
            loser = ("pixel_id" if _goal_prefers(optimization_goal, "page_id")
                     else "page_id")
            drop(loser, f"page_id + pixel_id is not a valid pair for "
                        f"{optimization_goal} without a CRM event source")

    return po, notes


def _validate_omnichannel_object(omni: Any) -> str | None:
    """Both halves present, each with its event, and all events the same one."""
    if not isinstance(omni, dict):
        return "promoted_object.omnichannel_object must be an object with 'app' and 'pixel'."
    halves = {k: omni.get(k) or [] for k in ("app", "pixel")}
    if missing := [k for k, v in halves.items() if not v]:
        return (f"promoted_object.omnichannel_object is missing {missing} — Meta needs "
                f"both the app and the pixel to optimise across website and app.")
    events: set[str] = set()
    for name, entries in halves.items():
        for entry in entries:
            if not isinstance(entry, dict):
                return f"promoted_object.omnichannel_object.{name} must hold objects."
            key = "application_id" if name == "app" else "pixel_id"
            if not entry.get(key):
                return f"promoted_object.omnichannel_object.{name} entry has no {key}."
            if name == "app" and not entry.get("object_store_urls"):
                return ("promoted_object.omnichannel_object.app entry has no "
                        "object_store_urls — Meta needs the app's store listing.")
            if not entry.get("custom_event_type"):
                return (f"promoted_object.omnichannel_object.{name} entry has no "
                        f"custom_event_type — each half names the event it optimises for.")
            events.add(str(entry["custom_event_type"]))
    if len(events) > 1:
        return (f"promoted_object.omnichannel_object optimises for {sorted(events)} — "
                f"Meta requires the app and pixel halves to name the SAME event.")
    return None


# Destination overrides the goal's rule: APP wants the app, messaging accepts none.
# Live 2026-10-05 — both were blocked here, not by Meta.
_DESTINATION_PROMOTED_OBJECT_RULES: dict[str, dict | None] = {
    "APP": {"all": ["application_id", "object_store_url"]},
    "MESSENGER": None,
    "INSTAGRAM_DIRECT": None,
    "WHATSAPP": None,
    "MESSAGING_INSTAGRAM_DIRECT_MESSENGER": None,
    "MESSAGING_MESSENGER_WHATSAPP": None,
    "MESSAGING_INSTAGRAM_DIRECT_WHATSAPP": None,
    "MESSAGING_INSTAGRAM_DIRECT_MESSENGER_WHATSAPP": None,
}

def validate_promoted_object(optimization_goal: str, promoted_object: dict | None,
                             destination_type: str | None = None) -> str | None:
    """Returns error message or None if valid."""
    # "Website and app": pixel and app both sit INSIDE omnichannel_object, so the
    # flat key rules below cannot see them.
    if promoted_object and promoted_object.get("omnichannel_object"):
        return _validate_omnichannel_object(promoted_object["omnichannel_object"])

    # A lone pixel_id is rejected by Meta ("invalid combination of parameters")
    # — it says WHICH pixel but not which event. Said plainly here, because the
    # goal tables below cannot express a dependency between two keys. Scoped to
    # the two goals this was actually proven on (live 2026-09-17: pixel alone
    # rejected, pixel + custom_event_type accepted, for both) — the legacy
    # CONVERSIONS goal is left alone, being unreachable under ODAX objectives
    # and untested here.
    if (optimization_goal in ("OFFSITE_CONVERSIONS", "VALUE")
            and promoted_object and promoted_object.get("pixel_id")
            and not promoted_object.get("custom_event_type")):
        return (
            "promoted_object has a pixel_id but no custom_event_type — Meta needs "
            "to know which conversion event on that pixel to optimise for. Add "
            "custom_event_type (e.g. 'PURCHASE', 'LEAD', or 'OTHER' with "
            "custom_event_str), or use custom_conversion_id instead of pixel_id."
        )

    # The destination outranks the goal: APP needs the app, messaging needs nothing.
    dest = (destination_type or "").upper()
    if dest in _DESTINATION_PROMOTED_OBJECT_RULES:
        rule = _DESTINATION_PROMOTED_OBJECT_RULES[dest]
        if rule is None:
            return None                      # destination makes it optional
    else:
        # Absent is fine for these goals — see _OPTIONAL_PROMOTED_OBJECT_GOALS. A
        # promoted_object that IS given still goes through every check below.
        if optimization_goal in _OPTIONAL_PROMOTED_OBJECT_GOALS and not promoted_object:
            return None
        rule = _PROMOTED_OBJECT_RULES.get(optimization_goal)
    if rule is None:
        return None  # no requirement for this goal

    if not promoted_object:
        required = rule.get("all") or rule.get("any", [[]])[0]
        where = f" with destination_type '{dest}'" if dest else ""
        return (
            f"promoted_object is required for optimization_goal '{optimization_goal}'{where} "
            f"— must include: {required}"
        )

    if "all" in rule:
        missing = [f for f in rule["all"] if f not in promoted_object]
        if missing:
            return (
                f"promoted_object for '{optimization_goal}' is missing required "
                f"fields: {missing}"
            )

    if "any" in rule:
        has_any = any(
            all(f in promoted_object for f in group) for group in rule["any"]
        )
        if not has_any:
            groups_str = " or ".join(str(g) for g in rule["any"])
            return (
                f"promoted_object for '{optimization_goal}' must include one of: {groups_str}"
            )

    # Ids that arrived as NAMES. The rulebook resolves a Custom Conversion name
    # to its id before emitting, but that resolution is best-effort: if the
    # lookup cannot run, the engine skips the dependency and the NAME is emitted
    # in the id's place. Meta's own reply to that is "(#100) Param
    # promoted_object[custom_conversion_id] must be a valid custom conversion id
    # id", which tells the user nothing about what to change. Caught here so the
    # name is quoted back instead.
    for key in ("custom_conversion_id", "pixel_id"):
        if promoted_object.get(key) and not str(promoted_object[key]).isdigit():
            return (
                f"promoted_object.{key} is '{promoted_object[key]}', which is a name, "
                f"not an id. It could not be looked up on this ad account — check the "
                f"spelling against the account's own list, or give the numeric id."
            )

    # page_id must be numeric if present
    if "page_id" in promoted_object:
        pid = str(promoted_object["page_id"])
        if not pid.isdigit():
            return (
                f"promoted_object.page_id '{pid}' must be a numeric string. "
                "Call meta_get_account_pages to find the correct page_id."
            )

    return None


def validate_campaign_promoted_object(campaign_objective: str, promoted_object: dict | None) -> str | None:
    """
    Validates promoted_object requirements driven by campaign objective (not optimization goal).
    Returns error message or None if valid.
    """
    rule = _OBJECTIVE_PROMOTED_OBJECT_RULES.get(campaign_objective)
    if rule is None:
        return None

    required_fields = rule["required_fields"]
    if not promoted_object:
        return rule["message"]

    missing = [f for f in required_fields if f not in promoted_object]
    if missing:
        return f"{rule['message']} Missing fields: {missing}"

    return None


# ---------------------------------------------------------------------------
# frequency_control_specs validation
# ---------------------------------------------------------------------------

# CAP = hard maximum, TARGET = average to aim for. Live-verified 2026-10-05.
_FREQUENCY_CONTROL_TYPES = frozenset({"NONE", "CAP", "TARGET"})


def validate_frequency_control_specs(specs: list) -> list[str]:
    """Returns list of error strings."""
    errors: list[str] = []
    if not isinstance(specs, list):
        return ["frequency_control_specs must be a list"]

    for i, spec in enumerate(specs):
        prefix = f"frequency_control_specs[{i}]"
        if not isinstance(spec, dict):
            errors.append(f"{prefix} must be a dict")
            continue
        if "event" not in spec:
            errors.append(f"{prefix}: missing required field 'event' (e.g. 'IMPRESSIONS')")
        if "interval_days" not in spec:
            errors.append(f"{prefix}: missing required field 'interval_days'")
        else:
            v = spec["interval_days"]
            if not isinstance(v, int) or v < 1 or v > 90:
                errors.append(f"{prefix}.interval_days must be an integer between 1 and 90, got {v!r}")
        if "max_frequency" not in spec:
            errors.append(f"{prefix}: missing required field 'max_frequency'")
        else:
            v = spec["max_frequency"]
            # Upper bound confirmed live 2026-10-05 by Meta's own rejection.
            if not isinstance(v, int) or v < 1 or v > 90:
                errors.append(f"{prefix}.max_frequency must be an integer between 1 and 90, got {v!r}")
        if "type" in spec and spec["type"] not in _FREQUENCY_CONTROL_TYPES:
            errors.append(f"{prefix}.type must be one of "
                          f"{sorted(_FREQUENCY_CONTROL_TYPES)}, got {spec['type']!r}")
    return errors


# ---------------------------------------------------------------------------
# Budget schedule validation
# ---------------------------------------------------------------------------

def validate_budget_schedule(
    budget_value: int,
    budget_value_type: str,
    time_start: int,
    time_end: int,
) -> list[str]:
    errors: list[str] = []
    if budget_value_type == "MULTIPLIER":
        if budget_value < 1:
            errors.append("budget_value for MULTIPLIER type must be >= 1 (e.g. 2 = double budget)")
        if budget_value > 100:
            errors.append("budget_value MULTIPLIER seems unreasonably high (> 100x) — double-check")
    if budget_value_type == "ABSOLUTE" and budget_value < 100:
        errors.append(
            "budget_value for ABSOLUTE type should be at least 100 (subunit minimum)"
        )
    duration_seconds = time_end - time_start
    if duration_seconds < 3600:
        errors.append("Budget schedule duration must be at least 1 hour (3600 seconds)")
    if duration_seconds > 86400 * 180:
        errors.append("Budget schedule duration cannot exceed 180 days")
    return errors


# ---------------------------------------------------------------------------
# Ad set schedule (dayparting) validation
# ---------------------------------------------------------------------------

_SCHEDULE_TIMEZONE_TYPES = ("USER", "ADVERTISER")


def coerce_adset_schedule(value: Any) -> tuple[list | None, str | None]:
    """Parse and shape-check `adset_schedule`: [{start_minute, end_minute, days}].

    Minutes count from midnight (0-1440) and days run 0-6 with 0 = Sunday. A
    JSON string is accepted, as the rulebook submits one. Only the shape is
    checked here — whether the ad set's budget allows dayparting is Meta's call,
    and it answers in its own words.
    """
    if value is None or value == "" or value == []:
        return None, None
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError as exc:
            return None, f"adset_schedule looks like JSON but did not parse: {exc}."
    if isinstance(value, dict):
        value = [value]
    if not isinstance(value, list):
        return None, f"adset_schedule must be a list of blocks, not {type(value).__name__}."

    errors: list[str] = []
    for i, block in enumerate(value):
        prefix = f"adset_schedule[{i}]"
        if not isinstance(block, dict):
            errors.append(f"{prefix} must be an object")
            continue
        start, end = block.get("start_minute"), block.get("end_minute")
        for key, v in (("start_minute", start), ("end_minute", end)):
            if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= 1440:
                errors.append(f"{prefix}.{key} must be an integer 0-1440 (minutes from midnight), got {v!r}")
        if isinstance(start, int) and isinstance(end, int) and start >= end:
            errors.append(f"{prefix}: start_minute ({start}) must be before end_minute ({end})")
        days = block.get("days")
        if (not isinstance(days, list) or not days
                or any(not isinstance(d, int) or isinstance(d, bool) or not 0 <= d <= 6 for d in days)):
            errors.append(f"{prefix}.days must be a non-empty list of 0-6 (0 = Sunday), got {days!r}")
        # Ads Manager's time zone dropdown: ADVERTISER = the ad account's zone
        # (Meta's default when absent), USER = the viewer's own zone.
        tz = block.get("timezone_type")
        if tz is not None:
            if isinstance(tz, str) and tz.strip().upper() in _SCHEDULE_TIMEZONE_TYPES:
                block["timezone_type"] = tz.strip().upper()
            else:
                errors.append(f"{prefix}.timezone_type must be USER (viewer's time zone) "
                              f"or ADVERTISER (ad account's time zone), got {tz!r}")
    if errors:
        return None, "; ".join(errors)
    return value, None


# ---------------------------------------------------------------------------
# Ad creative copy validation
# ---------------------------------------------------------------------------

def validate_ad_creative_copy(
    message: str,
    headline: str | None,
    headlines: list | None,
    description: str | None,
    descriptions: list | None,
    link_url: str,
    allow_empty_message: bool = False,
) -> list[str]:
    errors: list[str] = []
    if not allow_empty_message and (not message or not message.strip()):
        errors.append("message (ad body text) cannot be empty")
    if len(message) > 2200:
        errors.append(f"message is {len(message)} chars — Meta limit is 2200")
    if headline and len(headline) > 40:
        errors.append(f"headline is {len(headline)} chars — Meta limit is 40")
    if headlines:
        for i, h in enumerate(headlines):
            if not isinstance(h, str):
                errors.append(f"headlines[{i}] must be a string")
            elif len(h) > 40:
                errors.append(f"headlines[{i}] is {len(h)} chars — Meta limit is 40")
        if len(headlines) > 5:
            errors.append(f"headlines list has {len(headlines)} items — Meta allows max 5")
    if description and len(description) > 500:
        errors.append(f"description is {len(description)} chars — Meta limit is 500")
    if descriptions and len(descriptions) > 5:
        errors.append(f"descriptions list has {len(descriptions)} items — Meta allows max 5")
    if link_url and not link_url.lower().startswith(("http://", "https://")):
        errors.append(f"link_url '{link_url}' must start with http:// or https://")
    return errors


# ---------------------------------------------------------------------------
# Bid strategy ↔ amount validation
# ---------------------------------------------------------------------------

def validate_bid_strategy_constraints(
    bid_strategy: str | None,
    bid_amount: int | None,
    bid_constraints: dict | None,
) -> list[str]:
    errors: list[str] = []
    if not bid_strategy:
        return errors
    if bid_strategy in ("LOWEST_COST_WITH_BID_CAP", "COST_CAP"):
        if bid_amount is None:
            errors.append(
                f"bid_amount is required when bid_strategy='{bid_strategy}' "
                "(set it to your target bid/cost cap in account currency subunits)"
            )
        elif bid_amount <= 0:
            errors.append(f"bid_amount must be a positive integer, got {bid_amount!r}")
    if bid_strategy == "LOWEST_COST_WITH_MIN_ROAS":
        if not bid_constraints:
            errors.append(
                "bid_constraints is required for LOWEST_COST_WITH_MIN_ROAS "
                "— e.g. {\"roas_average_floor\": 20000} means 2.0 ROAS minimum"
            )
        elif "roas_average_floor" not in bid_constraints:
            errors.append(
                "bid_constraints.roas_average_floor is required for LOWEST_COST_WITH_MIN_ROAS "
                "(value is ROAS * 10000, e.g. 20000 = 2.0 ROAS)"
            )
    return errors
