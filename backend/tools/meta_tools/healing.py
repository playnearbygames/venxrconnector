"""
Self-healing layer for Meta Ads inputs and API error responses.

Two responsibilities:
  1. normalize_*() — fix predictable mistakes BEFORE the API call --NA
  2. heal_api_error() — enrich API errors with hints AFTER the API call --NA
"""

from __future__ import annotations

import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Meta error code → human-readable hint + recovery action
# ---------------------------------------------------------------------------
_TOKEN_EXPIRED_CODES = frozenset({102, 190, 463, 467})
_RATE_LIMIT_CODES = frozenset({4, 17, 341, 80000, 80001, 80002, 80003, 80004, 80005})
_PERMISSION_CODES = frozenset({10, 200, 270})
_NOT_FOUND_CODES = frozenset({803})

_CODE_HINTS: dict[int, str] = {
    190: "Your Meta access token has expired. Go to the Platforms page and reconnect Meta.",
    102: "Session has expired. Please reconnect your Meta account.",
    463: "Login session expired. Reconnect Meta from the Platforms page.",
    4:   "Meta API rate limit hit (application level). Wait a few minutes before retrying.",
    17:  "Meta API rate limit hit (user level). Wait 1–2 hours before retrying.",
    341: "Application rate limit reached. Retry in approximately 1 hour.",
    10:  "Missing OAuth permissions. Ensure ads_management and ads_read scopes are granted.",
    200: "Permission denied. Verify your Meta token has ads_management access.",
    270: "Ad account not permitted. Check the account status in Meta Business Manager.",
    803: "Object not found. Verify the ID exists and belongs to this ad account.",
    2635: (
        "Targeting audience is too narrow. Try broadening: increase age range, "
        "add more countries, or include more interests."
    ),
    1815047: (
        "Ad creative was rejected by Meta policy. Review Meta's advertising policies "
        "at https://www.facebook.com/policies/ads/ and revise your ad content."
    ),
    2446079: (
        "Ad set budget is below Meta's minimum. Increase daily_budget or lifetime_budget "
        "— the minimum is typically 100 subunits (e.g. ₹1 or $1)."
    ),
    1487390: (
        "Campaign not found. Verify campaign_id belongs to this account "
        "and hasn't been deleted."
    ),
    1885005: (
        "Ad account is disabled or has been flagged. Check account status in "
        "Meta Business Manager."
    ),
    100: "Invalid parameter. Check that all IDs are correct and exist.",
}

# Pattern-based hints (checked when no code match) — (regex, hint, recovery)
_MESSAGE_PATTERNS: list[tuple[str, str, str]] = [
    (
        r"token.*expired|expired.*token|invalid.*token",
        "Your Meta access token is invalid or expired. Reconnect from the Platforms page.",
        "reconnect_token",
    ),
    (
        r"budget.*low|low.*budget|minimum.*budget|budget.*minimum",
        "Budget is below Meta's minimum. Try increasing to at least 100 subunits (e.g. ₹1).",
        "increase_budget",
    ),
    (
        r"targeting.*narrow|audience.*too small|reach.*too low",
        "Audience is too narrow. Broaden age range, add more locations, or include more interests.",
        "broaden_targeting",
    ),
    (
        r"creative.*policy|policy.*reject|ad.*reject",
        "Creative rejected by Meta policy. Review https://www.facebook.com/policies/ads/",
        "review_creative",
    ),
    (
        r"permission|not authorized|unauthorized",
        "Missing permissions. Ensure ads_management and ads_read scopes are granted.",
        "check_permissions",
    ),
    (
        r"duplicate.*name|name.*already exist|already.*exist",
        "An object with this name may already exist. Use a unique name or check existing objects.",
        "use_unique_name",
    ),
    (
        r"invalid.*account|account.*invalid|act_",
        "Account ID format is invalid. Use format 'act_XXXXXXXXX' (e.g. 'act_1234567890').",
        "fix_account_id",
    ),
]


# ---------------------------------------------------------------------------
# Input normalization
# ---------------------------------------------------------------------------

def normalize_account_id(account_id: str) -> tuple[str, str | None]:
    """
    Auto-prefix act_ if the value is a bare numeric string.
    Returns (normalized_value, change_description_or_None).
    """
    s = account_id.strip()
    if s.isdigit():
        healed = f"act_{s}"
        return healed, f"account_id: '{account_id}' → '{healed}' (auto-prefixed act_)"
    if s != account_id:
        return s, f"account_id: stripped whitespace"
    return s, None


_ENUM_ALIASES: dict[str, str] = {
    "CREDIT": "FINANCIAL_PRODUCTS_SERVICES",
}


def normalize_enum(field: str, value: str) -> tuple[str, str | None]:
    """Uppercase and strip whitespace from enum-like string fields, applying known aliases."""
    if not isinstance(value, str):
        return value, None
    normalized = value.strip().upper()
    aliased = _ENUM_ALIASES.get(normalized, normalized)
    if aliased != value:
        return aliased, f"{field}: '{value}' → '{aliased}'"
    return aliased, None


def normalize_country_codes(countries: list) -> tuple[list, list[str]]:
    """Uppercase ISO country codes."""
    changes: list[str] = []
    result = []
    for c in countries:
        if isinstance(c, str):
            up = c.strip().upper()
            if up != c:
                changes.append(f"country code '{c}' → '{up}'")
            result.append(up)
        else:
            result.append(c)
    return result, changes


def normalize_targeting(targeting: dict) -> tuple[dict, list[str]]:
    """
    Auto-fix common targeting spec issues.
    Returns (healed_targeting, list_of_change_descriptions).
    """
    healed = dict(targeting)
    changes: list[str] = []

    # Uppercase country codes
    geo = healed.get("geo_locations")
    if isinstance(geo, dict):
        countries = geo.get("countries", [])
        if countries:
            fixed, c_changes = normalize_country_codes(countries)
            if c_changes:
                changes.extend(c_changes)
                healed["geo_locations"] = {**geo, "countries": fixed}

    # Clamp age_min / age_max to valid Meta range [13, 65]
    age_min = healed.get("age_min")
    if isinstance(age_min, int):
        clamped = max(13, min(65, age_min))
        if clamped != age_min:
            changes.append(f"age_min: clamped {age_min} → {clamped} (valid range: 13–65)")
            healed["age_min"] = clamped

    age_max = healed.get("age_max")
    if isinstance(age_max, int):
        clamped = max(13, min(65, age_max))
        if clamped != age_max:
            changes.append(f"age_max: clamped {age_max} → {clamped} (valid range: 13–65)")
            healed["age_max"] = clamped

    # Lowercase publisher_platforms (Meta expects lowercase)
    pub_platforms = healed.get("publisher_platforms")
    if isinstance(pub_platforms, list):
        fixed = [p.lower().strip() if isinstance(p, str) else p for p in pub_platforms]
        if fixed != pub_platforms:
            changes.append(f"publisher_platforms: lowercased values")
            healed["publisher_platforms"] = fixed

    return healed, changes


def normalize_inputs(
    *,
    account_id: str | None = None,
    status: str | None = None,
    objective: str | None = None,
    optimization_goal: str | None = None,
    billing_event: str | None = None,
    bid_strategy: str | None = None,
    name: str | None = None,
    targeting: dict | None = None,
    daily_budget: str | int | None = None,
    lifetime_budget: str | int | None = None,
    special_ad_categories: list | None = None,
) -> tuple[dict, list[str]]:
    """
    Normalize a set of common ad inputs.
    Returns (dict_of_normalized_values, list_of_change_descriptions).
    Only keys that were passed (non-None) are included in the result dict.
    """
    result: dict[str, Any] = {}
    changes: list[str] = []

    if account_id is not None:
        val, change = normalize_account_id(account_id)
        result["account_id"] = val
        if change:
            changes.append(change)

    for field, value in [
        ("status", status),
        ("objective", objective),
        ("optimization_goal", optimization_goal),
        ("billing_event", billing_event),
        ("bid_strategy", bid_strategy),
    ]:
        if value is not None:
            val, change = normalize_enum(field, value)
            result[field] = val
            if change:
                changes.append(change)

    if name is not None:
        stripped = name.strip()
        if stripped != name:
            changes.append(f"name: stripped whitespace")
        result["name"] = stripped

    if daily_budget is not None:
        result["daily_budget"] = str(daily_budget).strip()
    if lifetime_budget is not None:
        result["lifetime_budget"] = str(lifetime_budget).strip()

    if targeting is not None:
        healed_t, t_changes = normalize_targeting(targeting)
        result["targeting"] = healed_t
        changes.extend(t_changes)

    if special_ad_categories is not None:
        fixed = []
        for cat in special_ad_categories:
            val, change = normalize_enum("special_ad_categories", cat)
            fixed.append(val)
            if change:
                changes.append(change)
        result["special_ad_categories"] = fixed

    return result, changes


# ---------------------------------------------------------------------------
# API error enrichment
# ---------------------------------------------------------------------------

def heal_api_error(error_response: dict) -> dict:
    """
    Enrich a Meta API error response with a human-friendly hint and recovery action.
    Mutates and returns the response.

    Input must be a dict containing an 'error' key (the format returned by meta.py).
    """
    if not isinstance(error_response, dict) or "error" not in error_response:
        return error_response

    err = error_response["error"]
    if not isinstance(err, dict):
        return error_response

    code = err.get("code")
    subcode = err.get("error_subcode") or err.get("subcode")
    message = str(err.get("message", ""))

    # 1. Look up by subcode (more specific), then by code
    hint: str | None = None
    recovery: str | None = None

    if isinstance(subcode, int):
        hint = _CODE_HINTS.get(subcode)
    if hint is None and isinstance(code, int):
        hint = _CODE_HINTS.get(code)

    # 2. Pattern match on message text
    if hint is None:
        msg_lower = message.lower()
        for pattern, p_hint, p_recovery in _MESSAGE_PATTERNS:
            if re.search(pattern, msg_lower):
                hint = p_hint
                recovery = p_recovery
                break

    # 3. Classify recovery action from code
    if recovery is None:
        if code in _TOKEN_EXPIRED_CODES or subcode in _TOKEN_EXPIRED_CODES:
            recovery = "reconnect_token"
        elif code in _RATE_LIMIT_CODES or subcode in _RATE_LIMIT_CODES:
            recovery = "retry_later"
        elif code in _PERMISSION_CODES:
            recovery = "check_permissions"
        elif code in _NOT_FOUND_CODES:
            recovery = "verify_id"
        else:
            recovery = "check_inputs"

    if hint:
        err["hint"] = hint
    err["recovery"] = recovery

    if hint:
        logger.info("heal_api_error: added hint for error code=%s subcode=%s", code, subcode)

    return error_response


# ---------------------------------------------------------------------------
# Wrap helper: apply healing to any meta.py result
# ---------------------------------------------------------------------------

def wrap_result(result: dict, healed_fields: list[str] | None = None) -> dict:
    """
    Convert a raw meta.py result into the standard response envelope,
    applying error healing if the result contains an error.

    {success: true,  data: {...}, _healed: [...]}  — on success
    {success: false, error: {...}}                  — on failure (enriched)
    """
    if not isinstance(result, dict):
        return {
            "success": False,
            "error": {"message": "Unexpected response type from API", "code": "INTERNAL", "type": "internal"},
        }

    if "error" in result:
        enriched = heal_api_error(result)
        err = enriched["error"]
        if isinstance(err, dict):
            envelope = {"success": False, "error": err}
        else:
            envelope = {"success": False, "error": {"message": str(err), "code": "API_ERROR", "type": "api"}}
        return _attach_upstream(envelope)

    response: dict[str, Any] = {"success": True, "data": result}
    if healed_fields:
        response["_healed"] = healed_fields
    return _attach_upstream(response)


def _attach_upstream(envelope: dict) -> dict:
    """Attach the request's recorded upstream Graph API calls to the envelope.

    Populates the top-level `_upstream_calls` key so the LLM service can log the
    real graph.facebook.com URLs + params behind each MCP tool call. Never raises.
    """
    try:
        import upstream_trace
        calls = upstream_trace.collect()
        if calls:
            envelope["_upstream_calls"] = calls
    except Exception:
        pass
    return envelope
