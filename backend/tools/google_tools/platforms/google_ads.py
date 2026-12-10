"""
Google  Ads platform — uses the google-ads Python client library.
Docs: https://developers.google.com/google-ads/api/docs/client-libs/python
"""

import asyncio
import contextvars
import difflib
import logging
import re
import time
from datetime import date, timedelta

import httpx

import upstream_trace
from google.ads.googleads.client import GoogleAdsClient
from google.ads.googleads.errors import GoogleAdsException
from google.protobuf import field_mask_pb2
from google.protobuf.json_format import MessageToDict

from config import GOOGLE_ADS_APP_ID, GOOGLE_ADS_APP_SECRET, GOOGLE_ADS_DEVELOPER_TOKEN
from platforms import google_objective as objective_rules
from constants.constant import (
    GA_ID_FIELDS, GA_ENTITY_DIMS, GA_LEVEL_RESOURCE, GA_SEGMENT_SELECT, GA_STATUS_FIELD,
    GA_DIM_SELECT, GA_METRICS, GA_RESOURCE_BREAKDOWN, GA_RESOURCE_DIM_SELECT,
    GA_ADDITIVE_METRICS, GA_DATE_RANGES, GA_INSIGHTS_ROW_LIMIT, GA_CAMPAIGN_IS_METRICS,
    GA_ASSET_GROUP_METRICS ,GA_VIDEO_METRICS, GA_VIDEO_LEVELS, GA_VIDEO_BREAKDOWNS, GA_VIDEO_QUARTILES,)

from constants.constant import (
    GAQL_IS_MANAGER,
    GAQL_ALL_CLIENT_ACCOUNTS,
    MCC_CACHE_TTL_SECONDS,
    MCC_ERROR_CACHE_TTL_SECONDS,
    MIME_TO_GOOGLE_ADS_ENUM,
    SUPPORTED_ASSET_MIME_TYPES,
    TREE_LISTED_STATUSES,
    TREE_PAGE_DEFAULT_LIMIT,
)

logger = logging.getLogger(__name__)

#: Reported in every call log so a field that moved between API versions can
#: be told apart from a field that was never valid. Best-effort: the attribute
#: has moved around across releases and an unknown version is not worth an
#: import error at module load.
try:  # pragma: no cover - trivial introspection
    from google.ads.googleads import VERSION as _GOOGLE_ADS_LIB_VERSION
except Exception:  # pragma: no cover
    _GOOGLE_ADS_LIB_VERSION = "unknown"


def ga_error_details(exc: Exception) -> dict:
    """The machine-readable half of a Google Ads failure.

    `_friendly_ga_error` produces a sentence for a human. This produces the
    three things an operator needs to act: the error-code ENUM NAME (which is
    what Google’s docs and support are indexed by), the request id (which is
    what support asks for first), and the raw message. They are separate
    functions because a sentence that has been reworded for a chat window is
    no longer a code you can search for.

    Never raises: diagnostics that can throw are diagnostics you lose exactly
    when you need them.
    """
    details = {"error_code": "", "request_id": "", "error_message": str(exc or "")}
    if not isinstance(exc, GoogleAdsException):
        return details
    try:
        details["request_id"] = str(getattr(exc, "request_id", "") or "")
        first = exc.failure.errors[0]
        which = first.error_code._pb.WhichOneof("error_code")
        if which:
            details["error_code"] = getattr(first.error_code, which).name
        details["error_message"] = str(first.message or exc)
    except Exception:  # pragma: no cover - diagnostics must never throw
        pass
    return details


def _log_ga_call(event: str, *, customer_id: str = "", login_customer_id: str = "",
                 query: str = "", rows: int | None = None, exc: Exception | None = None,
                 **extra) -> None:
    """One line per Google Ads call, with everything needed to reproduce it.

    WHAT IS DELIBERATELY NOT HERE: the developer token value, the refresh
    token and the OAuth secret. Presence is the only fact worth logging about
    a credential — a log that carries the secret turns every log sink into a
    place the secret now lives.

    `login_customer_id` is logged as RESOLVED AND SENT, not as requested. The
    whole class of MCC bug is the header silently not being there, and a log
    of what we meant to send cannot show that.
    """
    fields = {
        "customer_id": customer_id or "-",
        # "" is a real, meaningful value here: no header was sent.
        "login_customer_id": login_customer_id or "(none)",
        "developer_token": "configured" if GOOGLE_ADS_DEVELOPER_TOKEN else "not used (retired by Google)",
        "client_lib": _GOOGLE_ADS_LIB_VERSION,
    }
    if rows is not None:
        fields["rows"] = rows
    if query:
        fields["gaql"] = " ".join(query.split())
    fields.update(extra)
    if exc is not None:
        fields.update(ga_error_details(exc))
        logger.error("ga_call %s %s", event,
                     " ".join(f"{k}={v!r}" for k, v in fields.items()))
        return
    logger.info("ga_call %s %s", event,
                " ".join(f"{k}={v!r}" for k, v in fields.items()))


def _friendly_ga_error(exc: Exception) -> str:
    """Turn an exception into a clean, user-readable sentence.

    A raw ``GoogleAdsException`` stringifies to the whole gRPC wrapper
    (``_InactiveRpcError … debug_error_string …``), which is useless in chat.
    Instead we pull the first failure's own ``message`` (Google's plain-English
    sentence) and reword the handful of codes worth a friendlier phrasing.
    Non-Google exceptions fall back to their plain string (already readable).
    """
    # OAuth client_id missing/miswired (not a Google Ads customer id). Live
    # dumps: "Could not determine client ID from request" on list-accounts.
    raw = str(exc or "")
    if "could not determine client id" in raw.lower() or (
        "invalid_request" in raw.lower() and "client" in raw.lower()
    ):
        if not (GOOGLE_ADS_APP_ID or "").strip():
            return (
                "Google Ads is not configured on the server "
                "(missing GOOGLE_ADS_APP_ID OAuth client). "
                "This is not your Ads account ID — ask an admin to set the "
                "Google Ads MCP OAuth app credentials."
            )
        return (
            "Google Ads OAuth client credentials look misconfigured "
            "(token refresh rejected the app client ID). "
            "Reconnect Google Ads or ask an admin to verify GOOGLE_ADS_APP_ID."
        )
    if isinstance(exc, GoogleAdsException):
        try:
            e0 = exc.failure.errors[0]
            which = e0.error_code._pb.WhichOneof("error_code")
            code = getattr(e0.error_code, which).name if which else ""
            if code in ("DUPLICATE_CAMPAIGN_NAME", "DUPLICATE_NAME"):
                return ("A campaign with this name already exists in this account. "
                        "Please use a different, unique name.")
            # Live 2026-07-20: inverted EU-political ints made create look like
            # CONTAINS_EU_POLITICAL_ADVERTISING → OPERATION_NOT_PERMITTED_FOR_CONTEXT.
            if code == "OPERATION_NOT_PERMITTED_FOR_CONTEXT":
                path = ""
                try:
                    bits = [p.field_name for p in (e0.location.field_path_elements or [])]
                    path = ".".join(bits)
                except Exception:
                    path = ""
                # VIDEO channel creates are not supported by the Google Ads API
                # (live 2026-07-22: maximize_conversions rejected; same class as
                # MUTATE_NOT_ALLOWED). Prefer Demand Gen for YouTube.
                path_l = path.lower()
                if "maximize_conversions" in path_l or "maximize_conversion_value" in path_l:
                    return (
                        "Google Ads API cannot create Video campaigns "
                        "(bidding mutate blocked). Create a Demand Gen campaign "
                        "instead and choose ad format VIDEO for YouTube creatives."
                    )
                base = e0.message or "The operation is not allowed for the given context."
                if path:
                    return f"{base} (field: {path})"
                return base
            if e0.message:
                return e0.message  # Google's own clean sentence
        except (AttributeError, IndexError, KeyError):
            pass
    return str(exc)


def _set_eu_political_advertising(client, campaign, value: str | None) -> None:
    """Set Campaign.contains_eu_political_advertising via the real v24 enum.

    Proto ints (verified via EuPoliticalAdvertisingStatusEnum):
      UNSPECIFIED=0, UNKNOWN=1,
      CONTAINS_EU_POLITICAL_ADVERTISING=2,
      DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING=3

    Older code mapped DOES_NOT_CONTAIN→2 / CONTAINS→3 (swapped). That declared
    every default create as EU political advertising and Google rejected the
    mutate with OPERATION_NOT_PERMITTED_FOR_CONTEXT (live 2026-07-20,
    customer 6164217342 — budget mutate OK, campaign mutate failed).
    """
    enum = client.enums.EuPoliticalAdvertisingStatusEnum
    name = (value or "DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING").strip().upper()
    if name == "CONTAINS_EU_POLITICAL_ADVERTISING":
        campaign.contains_eu_political_advertising = (
            enum.CONTAINS_EU_POLITICAL_ADVERTISING
        )
    else:
        campaign.contains_eu_political_advertising = (
            enum.DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING
        )


# Maps customer_id → {"is_manager": bool, "parent_mcc": str|None, "children": list[str], "cached_at": float}
_account_cache: dict = {}


def _is_cache_valid(customer_id: str) -> bool:
    entry = _account_cache.get(customer_id)
    if not entry:
        return False
    # AN ENTRY THAT CAME FROM A FAILURE IS NOT AN ANSWER, so it does not get
    # an answer’s lifetime. It exists only to stop a hard-failing account from
    # re-scanning the whole tree on every single call, and it expires in
    # seconds so a transient error cannot define this account for ten minutes.
    ttl = MCC_ERROR_CACHE_TTL_SECONDS if entry.get("error") else MCC_CACHE_TTL_SECONDS
    return time.time() - entry.get("cached_at", 0) < ttl


def _build_client_raw(refresh_token: str):
    """Build client without login_customer_id — used for MCC detection only."""
    logger.info("build_client_raw client_id=%r (len=%d)", GOOGLE_ADS_APP_ID, len(GOOGLE_ADS_APP_ID or ""))
    return GoogleAdsClient.load_from_dict({
        **({"developer_token": GOOGLE_ADS_DEVELOPER_TOKEN} if GOOGLE_ADS_DEVELOPER_TOKEN else {}),  # optional since 9 Sep 2026
        "refresh_token": refresh_token,
        "client_id": GOOGLE_ADS_APP_ID,
        "client_secret": GOOGLE_ADS_APP_SECRET,
        "use_proto_plus": True,
    })


def _cache_manager_children(ga, manager_id: str, now: float) -> list[str]:
    """Scan a manager's entire client tree and cache every non-manager descendant
    as child → parent_mcc=manager_id. Returns the child ids. login-customer-id is
    not needed here because a manager you can access is queried as itself."""
    children = []
    for row in ga.search(customer_id=manager_id, query=GAQL_ALL_CLIENT_ACCOUNTS):
        cc = row.customer_client
        if not cc.manager:
            child_id = str(cc.id)
            children.append(child_id)
            _account_cache[child_id] = {"is_manager": False, "parent_mcc": manager_id, "children": [], "cached_at": now}
    _account_cache[manager_id] = {"is_manager": True, "parent_mcc": None, "children": children, "cached_at": now}
    return children


def _discover_hierarchy(refresh_token: str, ga, now: float) -> bool:
    """Top-down discovery: for every accessible account that is a manager, cache its
    full child tree. Lets us learn a client account's parent_mcc (→ login-customer-id)
    when the client is queried directly (e.g. resolved from the entity store) without
    first going through get_campaigns/the manager."""
    try:
        cust_svc = _build_client_raw(refresh_token).get_service("CustomerService")
        accessible = [rn.split("/")[-1] for rn in cust_svc.list_accessible_customers().resource_names]
    except Exception as exc:
        _log_ga_call("list_accessible_customers", exc=exc)
        # FALSE MEANS "DID NOT LOOK", NOT "LOOKED AND FOUND NOTHING". The
        # caller uses this to decide whether a missing parent is a fact it may
        # cache or a question it never got to ask.
        return False
    _log_ga_call("list_accessible_customers", rows=len(accessible))
    for acct in accessible:
        try:
            is_manager = any(r.customer.manager for r in ga.search(customer_id=acct, query=GAQL_IS_MANAGER))
        except Exception as exc:
            logger.info("_discover_hierarchy: is_manager check failed for %s: %s", acct, exc)
            continue
        if is_manager:
            try:
                kids = _cache_manager_children(ga, acct, now)
                logger.info("_discover_hierarchy: manager %s → %d child account(s) cached", acct, len(kids))
            except Exception as exc:
                logger.info("_discover_hierarchy: child scan failed for manager %s: %s", acct, exc)
        elif not _is_cache_valid(acct):
            _account_cache[acct] = {"is_manager": False, "parent_mcc": None, "children": [], "cached_at": now}
    return True


def _detect_and_cache(refresh_token: str, customer_id: str) -> None:
    """Detect if customer_id is MCC or sub-account and cache the relationship."""
    if _is_cache_valid(customer_id):
        return
    try:
        client = _build_client_raw(refresh_token)
        ga = client.get_service("GoogleAdsService")
        now = time.time()
        # A) Direct detection — works when customer_id is directly accessible
        #    (a top-level account or a manager you own).
        try:
            is_manager = False
            for row in ga.search(customer_id=customer_id, query=GAQL_IS_MANAGER):
                is_manager = row.customer.manager
            if is_manager:
                _cache_manager_children(ga, customer_id, now)
                return
            # NOT a manager: do NOT conclude "parentless" here. A client account
            # under an MCC is often readable directly, yet a METRICS query against
            # it still needs login-customer-id=<parent MCC>. Fall through to
            # top-down discovery below to learn its parent before giving up.
        except Exception:
            # Not directly accessible → it's a client under a manager. Discover the
            # parent top-down so login-customer-id can be set.
            pass
        searched = _discover_hierarchy(refresh_token, ga, now)
        _found = _account_cache.get(customer_id, {}).get("parent_mcc")
        _log_ga_call("detect_hierarchy", customer_id=customer_id,
                     searched=searched, parent_mcc=_found or "(none)")
        if not _is_cache_valid(customer_id):
            # "NO PARENT" IS ONLY A FACT IF WE ACTUALLY LOOKED.
            #
            # Discovery that never ran — ListAccessibleCustomers refused, quota
            # exhausted — leaves exactly the same empty result as discovery
            # that ran and found nothing. Writing the first one into the cache
            # as `parent_mcc: None` told every later call, for ten minutes,
            # that this account has no manager. `_build_client` then sent no
            # login-customer-id, and a child account under an MCC cannot be
            # read without it. One transient failure became ten minutes of
            # missing campaign metadata, with nothing in the logs connecting
            # the two.
            #
            # The entry is still written — a hard-failing account must not
            # re-scan the whole tree on every call — but it is MARKED as
            # error-derived, which gives it a seconds-long TTL instead of a
            # ten-minute one and keeps it out of any success path.
            _account_cache[customer_id] = {
                "is_manager": False, "parent_mcc": None, "children": [],
                "cached_at": now,
                "error": None if searched else "hierarchy_discovery_unavailable",
            }
    except Exception as exc:
        _log_ga_call("detect_hierarchy", customer_id=customer_id, exc=exc)
        # Same reasoning as above, and more plainly: this entry exists because
        # something threw. It is not an answer about this account.
        _account_cache[customer_id] = {
            "is_manager": False, "parent_mcc": None, "children": [],
            "cached_at": time.time(),
            "error": ga_error_details(exc).get("error_code") or "detect_failed",
        }


# Stored customer -> login-customer-id mapping from the user's account grants
# (Selective Ad Account Access). Set per tool call by the server's account-access
# guard; request-scoped via contextvars (asyncio.to_thread copies the context).
_granted_login_ids: contextvars.ContextVar[dict] = contextvars.ContextVar(
    "granted_login_ids", default={}
)


def set_granted_login_ids(mapping: dict) -> None:
    """Hand the grants' stored login ids ({customer_id: login_customer_id},
    normalised digits) to _build_client for the current call."""
    _granted_login_ids.set(dict(mapping or {}))


def _build_client(refresh_token: str, customer_id: str = None, login_customer_id: str = None):
    """Build Google Ads client, setting login_customer_id for MCC access.

    login_customer_id resolution, in priority order:
      1. An explicit `login_customer_id` passed by the caller — used verbatim and
         skips MCC auto-detection entirely. This is the optional override callers
         (e.g. the executor, which knows the campaign's mcc_id) can supply. A login equal
         to `customer_id` itself counts as not supplied (an LLM often echoes
         customer_id), so steps 2-3 resolve the real parent MCC.
      2. The login id stored with the user's account grant for `customer_id`
         (see set_granted_login_ids) — skips MCC auto-detection.
      3. Otherwise auto-resolve: detect whether `customer_id` is a child of a
         manager and use that parent MCC (or, if customer_id IS a manager, itself).
    Digits-only is enforced so a formatted id ("123-456-7890") or a Meta-style
    "act_" value never reaches the header.
    """
    logger.info("build_client client_id=%r (len=%d)", GOOGLE_ADS_APP_ID, len(GOOGLE_ADS_APP_ID or ""))

    resolved_login = ""
    customer_digits = re.sub(r"[-\s]", "", str(customer_id or ""))
    explicit_login = re.sub(r"[-\s]", "", str(login_customer_id or ""))
    stored_login = _granted_login_ids.get().get(customer_digits) if customer_digits else None
    if explicit_login and explicit_login != customer_digits:
        # Explicit override — trust the caller, skip detection. An explicit login
        # equal to the customer itself (an LLM often echoes customer_id) is treated
        # as "not supplied": the stored / detected parent MCC is used instead, and
        # a manager or top-level account still resolves to itself below.
        resolved_login = explicit_login
    elif stored_login:
        resolved_login = stored_login
    elif customer_id:
        if not _is_cache_valid(customer_id):
            _detect_and_cache(refresh_token, customer_id)
        info = _account_cache.get(customer_id, {})
        if info.get("parent_mcc"):
            resolved_login = info["parent_mcc"]
        elif info.get("is_manager"):
            resolved_login = customer_id

    if resolved_login and not (resolved_login.isdigit() and len(resolved_login) == 10):
        raise ValueError(
            f"Invalid login_customer_id '{resolved_login}' — must be a 10-digit Google Ads "
            "customer ID (e.g. 1234567890), not a Meta account id or other platform's identifier."
        )

    config = {
        **({"developer_token": GOOGLE_ADS_DEVELOPER_TOKEN} if GOOGLE_ADS_DEVELOPER_TOKEN else {}),  # optional since 9 Sep 2026
        "refresh_token": refresh_token,
        "client_id": GOOGLE_ADS_APP_ID,
        "client_secret": GOOGLE_ADS_APP_SECRET,
        "use_proto_plus": True,
    }
    if resolved_login:
        config["login_customer_id"] = resolved_login

    client = GoogleAdsClient.load_from_dict(config)
    # Stamped on the client so a call log can report the header that was
    # actually sent rather than the one the caller hoped for.
    try:
        client.venxr_login_customer_id = resolved_login
    except Exception:  # pragma: no cover - defensive
        pass
    return _instrument_client(client)


# ---------------------------------------------------------------------------
# Upstream-call capture: wrap the gRPC service so every search/mutate against
# the Google Ads API is recorded (query + customer_id) for the admin MCP-call
# dashboard. Best-effort — any failure degrades to no capture, never an error.
# ---------------------------------------------------------------------------
def _instrument_client(client):
    try:
        orig_get_service = client.get_service

        def _get_service(name, *args, **kwargs):
            svc = orig_get_service(name, *args, **kwargs)
            return _instrument_service(svc, name)

        client.get_service = _get_service
    except Exception:  # pragma: no cover - defensive
        pass
    return client


def _instrument_service(svc, service_name: str):
    def _wrap_search(orig, label):
        def wrapper(*args, **kwargs):
            upstream_trace.record(
                label,
                customer_id=str(kwargs.get("customer_id", "")),
                query=str(kwargs.get("query", "") or ""),
            )
            return orig(*args, **kwargs)
        return wrapper

    def _wrap_mutate(orig, label):
        def wrapper(*args, **kwargs):
            ops = kwargs.get("operations")
            upstream_trace.record(
                label,
                customer_id=str(kwargs.get("customer_id", "")),
                operations=(len(ops) if hasattr(ops, "__len__") else None),
            )
            return orig(*args, **kwargs)
        return wrapper

    try:
        for meth in ("search", "search_stream"):
            orig = getattr(svc, meth, None)
            if callable(orig):
                setattr(svc, meth, _wrap_search(orig, f"{service_name}.{meth}"))
        for attr in dir(svc):
            if attr.startswith("mutate"):
                orig = getattr(svc, attr, None)
                if callable(orig):
                    setattr(svc, attr, _wrap_mutate(orig, f"{service_name}.{attr}"))
    except Exception:  # pragma: no cover - defensive (e.g. __slots__ service)
        pass
    return svc


def _mask(*fields):
    return field_mask_pb2.FieldMask(paths=list(fields))


def _is_roas_conversion_gate(exc: Exception) -> bool:
    """True when Google rejects TARGET_ROAS for lack of conversion history/volume."""
    if not isinstance(exc, GoogleAdsException):
        text = str(exc).lower()
        return "not_enough_conversions" in text or "not enough conversions" in text
    try:
        e0 = exc.failure.errors[0]
        which = e0.error_code._pb.WhichOneof("error_code")
        code = getattr(e0.error_code, which).name if which else ""
        msg = (e0.message or "").lower()
        if code in ("NOT_ENOUGH_CONVERSIONS", "OPERATION_NOT_PERMITTED_FOR_CONTEXT"):
            if "roas" in msg or "conversion" in msg or "target_roas" in msg:
                return True
            # Field path points at target_roas / bidding.
            try:
                path = ".".join(
                    p.field_name for p in (e0.location.field_path_elements or [])
                ).lower()
            except Exception:
                path = ""
            if "target_roas" in path or "bidding" in path:
                return True
        return code == "NOT_ENOUGH_CONVERSIONS"
    except Exception:
        return False


def _read_maximize_conversion_value_target_roas(
    client, customer_id: str, campaign_id: str,
) -> float | None:
    """GAQL readback of campaign.maximize_conversion_value.target_roas."""
    ga = client.get_service("GoogleAdsService")
    cid = str(campaign_id).split("/")[-1]
    query = f"""
        SELECT
          campaign.id,
          campaign.bidding_strategy_type,
          campaign.maximize_conversion_value.target_roas
        FROM campaign
        WHERE campaign.id = {cid}
        LIMIT 1
    """
    for row in ga.search(customer_id=customer_id, query=query):
        val = float(row.campaign.maximize_conversion_value.target_roas or 0.0)
        # Proto3 default 0.0 means "unset" for this field (no presence).
        return val if val > 0.0 else None
    return None


def _read_campaign_target_roas(
    client, customer_id: str, campaign_id: str,
) -> float | None:
    """GAQL readback of embedded campaign.target_roas.target_roas."""
    ga = client.get_service("GoogleAdsService")
    cid = str(campaign_id).split("/")[-1]
    query = f"""
        SELECT
          campaign.id,
          campaign.bidding_strategy_type,
          campaign.target_roas.target_roas,
          campaign.maximize_conversion_value.target_roas
        FROM campaign
        WHERE campaign.id = {cid}
        LIMIT 1
    """
    for row in ga.search(customer_id=customer_id, query=query):
        embedded = float(row.campaign.target_roas.target_roas or 0.0)
        if embedded > 0.0:
            return embedded
        nested = float(row.campaign.maximize_conversion_value.target_roas or 0.0)
        return nested if nested > 0.0 else None
    return None


def _ensure_maximize_conversion_value_target_roas(
    client, customer_id: str, campaign_resource_name: str, target_roas: float,
) -> float | None:
    """Read back target ROAS; if missing, update with an explicit field mask.

    Returns the persisted multiplier, or None if still unset after retry.
    """
    cid = str(campaign_resource_name).split("/")[-1]
    got = _read_maximize_conversion_value_target_roas(client, customer_id, cid)
    if got is not None and abs(got - float(target_roas)) <= 1e-9:
        return got

    # Create accepted the field but Ads Manager / readback showed no target —
    # force via update + nested field mask (same path Manager uses).
    try:
        campaign_svc = client.get_service("CampaignService")
        ga = client.get_service("GoogleAdsService")
        op = client.get_type("CampaignOperation")
        op.update.resource_name = ga.campaign_path(customer_id, cid)
        op.update._pb.maximize_conversion_value.target_roas = float(target_roas)
        op.update_mask.CopyFrom(
            _mask("maximize_conversion_value.target_roas"),
        )
        campaign_svc.mutate_campaigns(customer_id=customer_id, operations=[op])
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "ensure target_roas update failed for campaign %s: %s",
            cid, _friendly_ga_error(exc),
        )
        return got

    return _read_maximize_conversion_value_target_roas(client, customer_id, cid)


def _google_ads_row_to_dict(row) -> dict:
    """Convert a GoogleAdsRow proto-plus object into JSON-like dictionaries."""
    pb = getattr(row, "_pb", row)
    return MessageToDict(pb, preserving_proto_field_name=True)
def _ad_display_name(ad) -> str:
    """Return a human-readable name for an ad, falling back to first headline."""
    if ad.name:
        return ad.name
    try:
        headlines = list(ad.responsive_search_ad.headlines)
        if headlines:
            return headlines[0].text
    except Exception:
        pass
    try:
        if ad.expanded_text_ad.headline_part1:
            return ad.expanded_text_ad.headline_part1
    except Exception:
        pass
    return f"(Unnamed {ad.type_.name})"


#: The complete set GAQL accepts after DURING. Declared once, from the list
#: this module already documents, so the two cannot drift apart.
GAQL_DATE_PRESETS = frozenset({
    "TODAY", "YESTERDAY", "LAST_7_DAYS", "LAST_14_DAYS", "LAST_30_DAYS",
    "THIS_WEEK_SUN_TODAY", "THIS_WEEK_MON_TODAY",
    "LAST_WEEK_SUN_SAT", "LAST_WEEK_MON_SUN", "LAST_BUSINESS_WEEK",
    "THIS_MONTH", "LAST_MONTH", "THIS_QUARTER", "LAST_QUARTER",
    "THIS_YEAR", "LAST_YEAR", "ALL_TIME",
})

_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}$")


def _iso_or_reject(value: str) -> str:
    """An explicit date, or an error — never raw text in a query."""
    v = value.strip()
    if not _ISO_DATE.match(v):
        raise ValueError(
            f"Invalid date {value!r} — expected YYYY-MM-DD, a "
            f"\"YYYY-MM-DD to YYYY-MM-DD\" range, or one of: "
            + ", ".join(sorted(GAQL_DATE_PRESETS))
        )
    return v


def _date_filter(date_range: str) -> str:
    """Return a GAQL segments.date filter fragment.

    Accepts:
    - GAQL enum names: TODAY, LAST_7_DAYS, LAST_30_DAYS, THIS_MONTH, etc.
    - Custom ranges:   'YYYY-MM-DD,YYYY-MM-DD'  or  'YYYY-MM-DD to YYYY-MM-DD'
    """
    # EVERY BRANCH BELOW INTERPOLATES INTO GAQL, so every branch validates
    # first. `DURING {dr}` took the caller string verbatim, and the comma form
    # dropped both halves into quoted literals unchecked — either one could
    # close the quote and continue the query.
    dr = date_range.strip()
    if "," in dr:
        start, end = [d.strip() for d in dr.split(",", 1)]
        return (f"segments.date BETWEEN '{_iso_or_reject(start)}' "
                f"AND '{_iso_or_reject(end)}'")
    # "2026-04-01 to 2026-04-15" natural language form
    _to_match = re.match(r"(\d{4}-\d{2}-\d{2})\s+to\s+(\d{4}-\d{2}-\d{2})", dr, re.IGNORECASE)
    if _to_match:
        return f"segments.date BETWEEN '{_to_match.group(1)}' AND '{_to_match.group(2)}'"
    # Single ISO date → exact day
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", dr):
        return f"segments.date = '{dr}'"
    # GAQL enum constant — allowlisted, never passed through.
    preset = dr.upper()
    if preset not in GAQL_DATE_PRESETS:
        raise ValueError(
            f"Invalid date_range {date_range!r} — expected YYYY-MM-DD, a "
            f"\"YYYY-MM-DD to YYYY-MM-DD\" range, or one of: "
            + ", ".join(sorted(GAQL_DATE_PRESETS))
        )
    return f"segments.date DURING {preset}"


# ================================================================
# ACCOUNT & CUSTOMER
# ================================================================

def _sync_get_accessible_customers(refresh_token: str) -> dict:
    try:
        base_client = _build_client(refresh_token)
        svc = base_client.get_service("CustomerService")
        result = svc.list_accessible_customers()
        # list_accessible_customers returns resource names (IDs) ONLY — no display
        # name. Enrich each id with customer.descriptive_name (+ currency / manager
        # flag) via one query per account.
        accounts = []
        for rn in result.resource_names:
            cid = rn.split("/")[-1]
            rec = {"id": cid}
            try:
                # A client built with NO login_customer_id (as above) isn't enough
                # to query every directly-accessible customer here — some still
                # need login-customer-id set (e.g. reached via an MCC link), same
                # as any other per-account call in this module. Resolve it the same
                # way get_account/fetch_qc_details already do, instead of assuming
                # no header is ever needed for this endpoint specifically.
                acct_ga = _build_client(refresh_token, customer_id=cid).get_service("GoogleAdsService")
            except Exception as build_exc:
                logger.warning("get_accessible_customers: client build failed for %s: %s", cid, build_exc, exc_info=True)
                accounts.append(rec)
                continue
            try:
                for row in acct_ga.search(customer_id=cid, query=(
                    "SELECT customer.descriptive_name, customer.currency_code, "
                    "customer.manager FROM customer LIMIT 1"
                )):
                    rec["name"] = row.customer.descriptive_name
                    rec["currency"] = row.customer.currency_code or ""
                    rec["is_manager"] = row.customer.manager
            except Exception as sub_exc:
                logger.warning("get_accessible_customers: name lookup failed for %s: %s", cid, sub_exc, exc_info=True)
            accounts.append(rec)

            # If this accessible account is a MANAGER (MCC), list_accessible_customers
            # only surfaced the manager itself — its child accounts (where campaigns
            # actually live) are invisible. Expand them: query customer_client under
            # the manager, tagged with parent_mcc so the caller sees the lineage.
            # Best-effort per manager.
            if rec.get("is_manager"):
                try:
                    for crow in acct_ga.search(customer_id=cid, query=(
                        "SELECT customer_client.id, customer_client.descriptive_name, "
                        "customer_client.currency_code, customer_client.manager, "
                        "customer_client.level FROM customer_client "
                        "WHERE customer_client.level > 0"
                    )):
                        cc = crow.customer_client
                        child_id = str(cc.id)
                        if child_id == cid:
                            continue  # skip the manager's own self-row, if any
                        accounts.append({
                            "id": child_id,
                            "name": cc.descriptive_name,
                            "currency": cc.currency_code or "",
                            "is_manager": cc.manager,
                            "parent_mcc": cid,
                            "level": cc.level,
                        })
                except Exception as child_exc:
                    logger.warning(
                        "get_accessible_customers: child expansion failed for manager %s: %s",
                        cid, child_exc, exc_info=True,
                    )
        return {"data": accounts}
    except Exception as e:
        logger.error("get_accessible_customers error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_get_account(refresh_token: str, customer_id: str, login_customer_id: str = None) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        ga = client.get_service("GoogleAdsService")
        query = """
            SELECT
              customer.id, customer.descriptive_name, customer.currency_code,
              customer.time_zone, customer.auto_tagging_enabled, customer.status
            FROM customer LIMIT 1
        """
        for row in ga.search(customer_id=customer_id, query=query):
            c = row.customer
            return {
                "id": str(c.id), "name": c.descriptive_name,
                "currency_code": c.currency_code, "time_zone": c.time_zone,
                "auto_tagging_enabled": c.auto_tagging_enabled, "status": c.status.name,
            }
        return {"error": "No customer found"}
    except Exception as e:
        logger.error("get_account error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _qc_campaigns_for(refresh_token: str, customer_id: str, login_customer_id: str = None) -> list[dict]:
    """Build the campaign → ad group → ad tree for ONE (leaf) account via three
    GAQL queries (id/name/status only). Each campaign carries its account_id."""
    client = _build_client(refresh_token, customer_id, login_customer_id)
    ga = client.get_service("GoogleAdsService")

    campaigns: dict[str, dict] = {}
    for row in ga.search(customer_id=customer_id, query=(
        "SELECT campaign.id, campaign.name, campaign.status "
        "FROM campaign WHERE campaign.status != 'REMOVED'"
    )):
        c = row.campaign
        campaigns[str(c.id)] = {
            "id": str(c.id), "name": c.name, "status": c.status.name,
            "account_id": customer_id, "ad_groups": [],
        }

    adgroups: dict[str, dict] = {}
    for row in ga.search(customer_id=customer_id, query=(
        "SELECT ad_group.id, ad_group.name, ad_group.status, campaign.id "
        "FROM ad_group WHERE ad_group.status != 'REMOVED'"
    )):
        g = row.ad_group
        node = {"id": str(g.id), "name": g.name, "status": g.status.name, "ads": []}
        adgroups[str(g.id)] = node
        parent = campaigns.get(str(row.campaign.id))
        if parent is not None:
            parent["ad_groups"].append(node)

    for row in ga.search(customer_id=customer_id, query=(
        "SELECT ad_group_ad.ad.id, ad_group_ad.ad.name, ad_group_ad.status, ad_group.id "
        "FROM ad_group_ad WHERE ad_group_ad.status != 'REMOVED'"
    )):
        ad = row.ad_group_ad.ad
        parent = adgroups.get(str(row.ad_group.id))
        if parent is not None:
            parent["ads"].append({
                "id": str(ad.id),
                "name": ad.name or f"Ad {ad.id}",
                "status": row.ad_group_ad.status.name,
            })

    return list(campaigns.values())


# ── The tree, a page at a time (lazy pickers) ────────────────────────────────
#
# _sync_get_qc_details reads every campaign, ad group and ad before a picker can
# draw (three queries per account, per child of an MCC). A lazy picker needs the
# campaigns — one light query — and a node's children only when it is opened.
# Same rows as the full tree: REMOVED excluded, each campaign with its account.

def _tree_name_clauses(field: str, id_field: str, name_filter: str | None) -> list[str]:
    """The WHERE clause(s) for a search — one query per clause, results merged.

    Name contains (case-insensitive, as the full-tree picker's search was). All
    digits ALSO matches that exact id — GAQL cannot OR two conditions, so that is
    a second query: "6519493" still finds "C6519493_IN_…" by name.
    """
    q = (name_filter or "").strip()
    if not q:
        return [""]
    import re as _re
    by_name = f" AND {field} REGEXP_MATCH '(?i).*{_gaql_str(_re.escape(q))}.*'"
    return [by_name, f" AND {id_field} = {q}"] if q.isdigit() else [by_name]


def _tree_accounts(refresh_token: str, customer_id: str, login_customer_id: str = None) -> list[str]:
    """The leaf accounts whose campaigns the tree shows — an MCC's children."""
    _build_client(refresh_token, customer_id, login_customer_id)   # fills the MCC cache
    info = _account_cache.get(customer_id, {})
    if info.get("is_manager") and info.get("children"):
        return list(info["children"])
    return [customer_id]


def _tree_campaigns(refresh_token: str, customer_id: str, statuses: tuple, name_filter: str | None,
                    login_customer_id: str = None, strict: bool = False) -> list[dict]:
    # Read fresh on every page (no cache). ORDER BY keeps the order the same from
    # one read to the next, so offset pages neither skip nor repeat a campaign.
    status_in = ", ".join(f"'{s}'" for s in statuses)
    rows: list[dict] = []
    for account in _tree_accounts(refresh_token, customer_id, login_customer_id):
        try:
            client = _build_client(refresh_token, account, login_customer_id)
            ga = client.get_service("GoogleAdsService")
            found: dict[str, dict] = {}
            for clause in _tree_name_clauses("campaign.name", "campaign.id", name_filter):
                for row in ga.search(customer_id=account, query=(
                    "SELECT campaign.id, campaign.name, campaign.status FROM campaign "
                    f"WHERE campaign.status IN ({status_in})" + clause + " ORDER BY campaign.id"
                )):
                    c = row.campaign
                    found.setdefault(str(c.id), {"id": str(c.id), "name": c.name,
                                                  "status": c.status.name, "account_id": account})
            # Id order within the account whatever the search merged, so the
            # offset pages stay stable from one read to the next.
            rows.extend(sorted(found.values(), key=lambda r: int(r["id"])))
        except Exception as child_exc:  # noqa: BLE001 — as qc_details: skip the child
            # Past the first page a skipped child would shift every offset after
            # it and campaigns would silently go missing — fail, so it is retried.
            if account == customer_id or strict:
                raise
            logger.warning("tree_page: skipping child %s: %s", account, child_exc)
    return rows


def _tree_counts(refresh_token: str, account: str, campaign_ids: list[str],
                 login_customer_id: str = None) -> tuple[dict, dict]:
    """Ad groups and ads per campaign, counted as the full tree held them."""
    if not campaign_ids:
        return {}, {}
    client = _build_client(refresh_token, account, login_customer_id)
    ga = client.get_service("GoogleAdsService")
    ids = ", ".join(campaign_ids)
    groups: dict[str, int] = {}
    ads: dict[str, int] = {}
    for row in ga.search(customer_id=account, query=(
        "SELECT campaign.id, ad_group.id FROM ad_group "
        f"WHERE ad_group.status != 'REMOVED' AND campaign.id IN ({ids})"
    )):
        groups[str(row.campaign.id)] = groups.get(str(row.campaign.id), 0) + 1
    for row in ga.search(customer_id=account, query=(
        "SELECT campaign.id, ad_group_ad.ad.id FROM ad_group_ad "
        "WHERE ad_group_ad.status != 'REMOVED' AND ad_group.status != 'REMOVED' "
        f"AND campaign.id IN ({ids})"
    )):
        ads[str(row.campaign.id)] = ads.get(str(row.campaign.id), 0) + 1
    return groups, ads


def _sync_get_tree_page(refresh_token: str, customer_id: str, level: str = "campaign",
                        campaign_id: str = None, ad_group_id: str = None,
                        after: str = None, limit: int = TREE_PAGE_DEFAULT_LIMIT, name_filter: str = None,
                        status_filter: str = "", login_customer_id: str = None) -> dict:
    """One page of an account's campaign → ad group → ad tree.

    campaign: the account's campaigns (an MCC's children's) — `after` is the
              previous page's next_cursor; each row has account_id, ad_group_count
              and ad_count. `status_filter` narrows ENABLED / PAUSED.
    ad_group: every ad group of `campaign_id`, or the account's when searching.
    ad:       every ad of `ad_group_id` (or of `campaign_id`), or the account's
              when searching.
    Child rows carry their parents (campaign / ad_group) for placing a search hit.
    `customer_id` for a child level is the campaign's own account_id.
    """
    try:
        if level == "campaign":
            asked = [s.strip() for s in (status_filter or "").upper().split(",") if s.strip()]
            # A filter only narrows inside what the tree lists: REMOVED finds
            # nothing, as it did when the full tree never held a removed campaign.
            wanted = tuple(s for s in asked if s in TREE_LISTED_STATUSES) if asked else TREE_LISTED_STATUSES
            if not wanted:
                return {"data": [], "next_cursor": None, "total_count": 0}
            start = int(after or 0)
            rows = _tree_campaigns(refresh_token, customer_id, wanted, name_filter, login_customer_id,
                                   strict=start > 0)
            page = [dict(r) for r in rows[start:start + limit]]
            by_account: dict[str, list[str]] = {}
            for r in page:
                by_account.setdefault(r["account_id"], []).append(r["id"])
            for account, ids in by_account.items():
                try:
                    groups, ads = _tree_counts(refresh_token, account, ids, login_customer_id)
                except Exception as count_exc:  # noqa: BLE001 — counts are not worth the page
                    logger.warning("tree_page: no counts for %s: %s", account, count_exc)
                    continue
                for r in page:
                    if r["account_id"] == account:
                        r["ad_group_count"] = groups.get(r["id"], 0)
                        r["ad_count"] = ads.get(r["id"], 0)
            end = start + len(page)
            return {"data": page, "next_cursor": str(end) if end < len(rows) else None,
                    "total_count": len(rows)}

        # A node's children come from the campaign's own account. A search with no
        # node runs across the tree's accounts — an MCC's children, as the full
        # tree held them; a child that fails is skipped, as qc_details skips it.
        accounts = ([customer_id] if campaign_id or ad_group_id
                    else _tree_accounts(refresh_token, customer_id, login_customer_id))
        rows: list[dict] = []
        for account in accounts:
            try:
                rows.extend(_tree_children(refresh_token, account, level, campaign_id,
                                           ad_group_id, name_filter, login_customer_id))
            except Exception as child_exc:  # noqa: BLE001
                if account == customer_id:
                    raise
                logger.warning("tree_page: skipping child %s: %s", account, child_exc)
        return {"data": rows, "next_cursor": None, "total_count": len(rows)}
    except Exception as e:
        logger.error("get_tree_page error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _tree_children(refresh_token: str, account: str, level: str, campaign_id: str | None,
                   ad_group_id: str | None, name_filter: str | None,
                   login_customer_id: str = None) -> list[dict]:
    """One account's ad groups or ads for the tree, each with its parents."""
    client = _build_client(refresh_token, account, login_customer_id)
    ga = client.get_service("GoogleAdsService")
    campaign_fields = "campaign.id, campaign.name, campaign.status"

    def parent(c) -> dict:
        return {"id": str(c.id), "name": c.name, "status": c.status.name, "account_id": account}

    if level == "ad_group":
        where = "WHERE ad_group.status != 'REMOVED' AND campaign.status != 'REMOVED'"
        if campaign_id:
            where += f" AND campaign.id = {campaign_id}"
        groups, seen_ids = [], set()
        for clause in _tree_name_clauses("ad_group.name", "ad_group.id", name_filter):
            for row in ga.search(customer_id=account, query=(
                f"SELECT ad_group.id, ad_group.name, ad_group.status, {campaign_fields} "
                f"FROM ad_group {where}{clause}"
            )):
                g = row.ad_group
                if str(g.id) in seen_ids:
                    continue
                seen_ids.add(str(g.id))
                groups.append({"id": str(g.id), "name": g.name, "status": g.status.name,
                               "campaign_id": str(row.campaign.id), "account_id": account,
                               "campaign": parent(row.campaign)})
        if campaign_id and groups:
            # Ads per ad group, so an ad group ticked unopened counts what it brings.
            per: dict[str, int] = {}
            for row in ga.search(customer_id=account, query=(
                "SELECT ad_group.id, ad_group_ad.ad.id FROM ad_group_ad "
                "WHERE ad_group_ad.status != 'REMOVED' AND ad_group.status != 'REMOVED' "
                f"AND campaign.id = {campaign_id}"
            )):
                per[str(row.ad_group.id)] = per.get(str(row.ad_group.id), 0) + 1
            for g in groups:
                g["ad_count"] = per.get(g["id"], 0)
        return groups

    where = ("WHERE ad_group_ad.status != 'REMOVED' AND ad_group.status != 'REMOVED' "
             "AND campaign.status != 'REMOVED'")
    if ad_group_id:
        where += f" AND ad_group.id = {ad_group_id}"
    elif campaign_id:
        where += f" AND campaign.id = {campaign_id}"
    ads, seen_ids = [], set()
    for clause in _tree_name_clauses("ad_group_ad.ad.name", "ad_group_ad.ad.id", name_filter):
        for row in ga.search(customer_id=account, query=(
            "SELECT ad_group_ad.ad.id, ad_group_ad.ad.name, ad_group_ad.status, "
            f"ad_group.id, ad_group.name, ad_group.status, {campaign_fields} "
            f"FROM ad_group_ad {where}{clause}"
        )):
            ad, g = row.ad_group_ad.ad, row.ad_group
            if str(ad.id) in seen_ids:
                continue
            seen_ids.add(str(ad.id))
            ads.append({"id": str(ad.id), "name": ad.name or f"Ad {ad.id}",
                        "status": row.ad_group_ad.status.name,
                        "ad_group_id": str(g.id), "campaign_id": str(row.campaign.id),
                        "account_id": account,
                        "ad_group": {"id": str(g.id), "name": g.name, "status": g.status.name},
                        "campaign": parent(row.campaign)})
    return ads


def _sync_get_qc_details(refresh_token: str, customer_id: str, login_customer_id: str = None) -> dict:
    """Full campaign → ad group → ad tree for an account in one call.

    Minimal fields (id, name, status). REMOVED objects excluded. If the id is an
    MCC (manager), campaigns from ALL its child accounts are aggregated — a
    manager has no campaigns of its own.
    Returns: {customer_id, is_mcc, campaigns: [{id, name, status, account_id,
              ad_groups: [{id, name, status, ads: [{id, name, status}]}]}], counts}.
    """
    try:
        _build_client(refresh_token, customer_id, login_customer_id)  # populate the MCC/child cache
        info = _account_cache.get(customer_id, {})

        if info.get("is_manager") and info.get("children"):
            campaigns: list[dict] = []
            for child_id in info["children"]:
                try:
                    campaigns.extend(_qc_campaigns_for(refresh_token, child_id, login_customer_id))
                except Exception as child_exc:  # noqa: BLE001
                    logger.warning("qc_details: skipping child %s: %s", child_id, child_exc)
            is_mcc = True
        else:
            campaigns = _qc_campaigns_for(refresh_token, customer_id, login_customer_id)
            is_mcc = False

        ad_groups = sum(len(c["ad_groups"]) for c in campaigns)
        ads = sum(len(g["ads"]) for c in campaigns for g in c["ad_groups"])
        return {
            "customer_id": customer_id,
            "is_mcc": is_mcc,
            "campaigns": campaigns,
            "counts": {"campaigns": len(campaigns), "ad_groups": ad_groups, "ads": ads},
        }
    except Exception as e:
        logger.error("get_qc_details error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_list_account_budgets(refresh_token: str, customer_id: str, login_customer_id: str = None) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        ga = client.get_service("GoogleAdsService")
        query = """
            SELECT
              account_budget.id, account_budget.name, account_budget.status,
              account_budget.amount_served_micros,
              account_budget.approved_spending_limit_micros,
              account_budget.approved_start_date_time,
              account_budget.approved_end_date_time,
              customer.currency_code
            FROM account_budget
        """
        budgets = []
        for row in ga.search(customer_id=customer_id, query=query):
            b = row.account_budget
            currency = row.customer.currency_code or "unknown"
            budgets.append({
                "id": str(b.id), "name": b.name, "status": b.status.name,
                "currency": currency,
                "amount_served": round(b.amount_served_micros / 1_000_000, 2),
                "approved_spending_limit": round(b.approved_spending_limit_micros / 1_000_000, 2) if b.approved_spending_limit_micros else None,
                "approved_start_date_time": b.approved_start_date_time,
                "approved_end_date_time": b.approved_end_date_time,
            })
        return {"account_budgets": budgets}
    except Exception as e:
        logger.error("list_account_budgets error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_list_customer_clients(refresh_token: str, customer_id: str, login_customer_id: str = None) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        ga = client.get_service("GoogleAdsService")
        query = """
            SELECT
              customer_client.id, customer_client.descriptive_name,
              customer_client.currency_code, customer_client.time_zone,
              customer_client.status, customer_client.manager, customer_client.level
            FROM customer_client
        """
        clients = []
        for row in ga.search(customer_id=customer_id, query=query):
            cc = row.customer_client
            clients.append({
                "id": str(cc.id), "name": cc.descriptive_name,
                "currency_code": cc.currency_code, "time_zone": cc.time_zone,
                "status": cc.status.name, "is_manager": cc.manager, "level": cc.level,
            })
        return {"customer_clients": clients}
    except Exception as e:
        logger.error("list_customer_clients error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_get_billing_info(refresh_token: str, customer_id: str, login_customer_id: str = None) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        ga = client.get_service("GoogleAdsService")
        query = """
            SELECT
              billing_setup.id, billing_setup.status,
              billing_setup.start_date_time, billing_setup.end_date_time,
              billing_setup.payments_account
            FROM billing_setup LIMIT 1
        """
        for row in ga.search(customer_id=customer_id, query=query):
            b = row.billing_setup
            return {
                "id": str(b.id), "status": b.status.name,
                "start_date_time": b.start_date_time, "end_date_time": b.end_date_time,
                "payments_account": b.payments_account,
            }
        return {"billing_info": None}
    except Exception as e:
        logger.error("get_billing_info error: %s", e)
        return {"error": _friendly_ga_error(e)}


# ================================================================
# CAMPAIGN MANAGEMENT
# ================================================================

def _gaql_str(value: str) -> str:
    """Escape a user-supplied string for safe use inside a GAQL single-quoted
    literal (prevents the name from breaking out of the query / injection)."""
    return str(value).replace("\\", "\\\\").replace("'", "\\'")

def _read_objectives(svc, cust_id: str) -> dict:
    """Conversion-goal evidence for one account.

    RETURNS AN EXPLICIT OUTCOME, not a bare mapping:

        {"ok": True,  "by_campaign": {campaign_id: {...}}}   the read worked
        {"ok": False, "by_campaign": {}}                     the read failed

    The two were previously indistinguishable. Both a failure and a successful
    read that simply found no goal rows returned `{}`, so `bool(evidence)` —
    the only thing the caller had to go on — reported "conversion goals could
    not be read" for an account that was read perfectly well and genuinely has
    no goals configured. That is the absence-of-evidence versus
    evidence-of-absence confusion this module exists to avoid.

    THREE QUERIES PER ACCOUNT, NOT PER CAMPAIGN. Google splits the goal
    configuration across three resources and all three are account-wide reads,
    so an account with 400 campaigns costs the same three operations as one
    with 4. That matters: the per-campaign version of this would have added
    1,200 operations to a daily cap of 15,000.

      conversion_goal_campaign_config   does this campaign use its own goals or
                                        the account's? Without it, every
                                        campaign on the account default reads
                                        as having no goals at all — which is
                                        most campaigns on most accounts.
      campaign_conversion_goal          the campaign's own overrides.
      customer_conversion_goal          the account defaults they fall back to.

    A failure here is reported as `goals_known: False`, never as "no goals":
    the first is an absence of evidence and the second is evidence of absence,
    and only the second is allowed to mean anything.
    """
    levels: dict[str, str] = {}
    per_campaign: dict[str, list] = {}
    customer_goals: list = []
    try:
        for row in svc.search(customer_id=cust_id, query="""
            SELECT campaign.id, conversion_goal_campaign_config.goal_config_level
            FROM conversion_goal_campaign_config
        """):
            levels[str(row.campaign.id)] = (
                row.conversion_goal_campaign_config.goal_config_level.name
            )

        for row in svc.search(customer_id=cust_id, query="""
            SELECT campaign.id, campaign_conversion_goal.category,
                   campaign_conversion_goal.origin,
                   campaign_conversion_goal.biddable
            FROM campaign_conversion_goal
        """):
            g = row.campaign_conversion_goal
            per_campaign.setdefault(str(row.campaign.id), []).append({
                "category": g.category.name, "origin": g.origin.name,
                "biddable": bool(g.biddable), "goal_config_level": "CAMPAIGN",
            })

        for row in svc.search(customer_id=cust_id, query="""
            SELECT customer_conversion_goal.category,
                   customer_conversion_goal.origin,
                   customer_conversion_goal.biddable
            FROM customer_conversion_goal
        """):
            g = row.customer_conversion_goal
            customer_goals.append({
                "category": g.category.name, "origin": g.origin.name,
                "biddable": bool(g.biddable), "goal_config_level": "CUSTOMER",
            })
    except Exception as exc:
        logger.warning("get_campaigns: conversion goals unreadable for %s: %s",
                       cust_id, exc)
        return {"ok": False, "by_campaign": {}}

    ids = set(levels) | set(per_campaign)
    return {
        "ok": True,
        "by_campaign": {
            cid: {
                "goals": objective_rules.effective_goals(
                    per_campaign.get(cid, []), customer_goals, levels.get(cid),
                ),
                "goals_known": True,
            }
            for cid in ids
        },
    }


def _with_objective(row: dict, evidence: dict) -> dict:
    """Attach the normalised objective to one campaign row.

    `evidence["ok"]` is False only when the account goal read FAILED; every
    campaign in it is then UNCLASSIFIED, which is a different answer from
    NO_GUIDANCE and is meant to be. A successful read that found nothing says
    `ok: True` with no rows, and those campaigns are honestly NO_GUIDANCE.
    """
    found = evidence.get("by_campaign", {}).get(str(row.get("id")))
    verdict, reason = objective_rules.classify({
        "goals": (found or {}).get("goals") or [],
        # Whether the READ succeeded — never whether it returned rows. No row
        # for this campaign in a successful read is a real finding: the
        # campaign has no goal configuration at all.
        "goals_known": bool(evidence.get("ok")),
        "advertising_channel_sub_type": row.get("channel_sub_type"),
        "bidding_strategy_type": row.get("bidding_strategy_type"),
    })
    return {**row, "objective": verdict, "objective_reason": reason}




#: Google's stored end for a campaign with NO end date. Not a real end.
_GA_NO_END_DATE = "2037-12-30"


def _campaign_schedule(campaign) -> dict:
    """A campaign's own start/end as `start_date` / `end_date`.

    Google returns `start_date_time` / `end_date_time` as "YYYY-MM-DD HH:MM:SS"
    in the account's timezone; passed through as-is (callers take the date
    part, so no timezone shift is introduced here). Empty → None, and Google's
    "no end date" sentinel (2037-12-30) → None, so an open-ended campaign
    reads as ongoing rather than as ending in 2037.
    """
    start = getattr(campaign, "start_date_time", "") or None
    end = getattr(campaign, "end_date_time", "") or None
    if end and str(end).startswith(_GA_NO_END_DATE):
        end = None
    return {"start_date": start, "end_date": end}


def _sync_get_campaigns(refresh_token: str, customer_id: str, name_filter: str = None, login_customer_id: str = None) -> dict:
    try:
        _build_client(refresh_token, customer_id, login_customer_id)  # ensure cache populated
        info = _account_cache.get(customer_id, {})

        esc = _gaql_str(name_filter) if name_filter else None

        def _fetch(svc, cust_id: str, select_extra: str, row_map) -> list[dict]:
            # Resolution: EXACT name match first, fall back to partial (LIKE);
            # no name_filter -> return all (non-REMOVED) campaigns.
            def _q(name_clause: str) -> list[dict]:
                query = f"""
                    SELECT
                      campaign.id, campaign.name, campaign.status,
                      campaign.advertising_channel_type,
                      campaign.advertising_channel_sub_type,
                      campaign.bidding_strategy_type,
                      campaign.start_date_time, campaign.end_date_time,
                      campaign_budget.amount_micros,
                      customer.currency_code{select_extra}
                    FROM campaign
                    WHERE campaign.status != 'REMOVED'{name_clause}
                    ORDER BY campaign.name
                """
                return [row_map(row) for row in svc.search(customer_id=cust_id, query=query)]
            if not esc:
                return _q("")
            rows = _q(f" AND campaign.name = '{esc}'")
            if not rows:
                rows = _q(f" AND campaign.name LIKE '%{esc}%'")
            # If name_filter matches the account name itself, return all campaigns for that account
            if not rows and esc:
                try:
                    c_rows = _q(" AND customer.descriptive_name LIKE '%" + esc + "%'")
                    if c_rows:
                        return c_rows
                except Exception:
                    pass

            if not rows and ("/" in esc or "_" in esc):
                import re
                frags = [f.strip() for f in re.split(r"[/_]+", esc) if len(f.strip()) >= 5 and not f.strip().isdigit()]
                for frag in sorted(frags, key=len, reverse=True):
                    f_esc = _gaql_str(frag)
                    rows = _q(f" AND campaign.name LIKE '%{f_esc}%'")
                    if rows:
                        break
            return rows

        if info.get("is_manager") and info.get("children"):
            all_campaigns = []
            # Why the failures are collected rather than only logged: see the
            # return below.
            child_errors: list[str] = []
            for child_id in info["children"]:
                try:
                    child_client = _build_client(refresh_token, child_id)
                    ga = child_client.get_service("GoogleAdsService")
                    child_campaigns = _fetch(
                        ga, child_id, ", customer.descriptive_name",
                        lambda row, _cid=child_id: {
                            "id": str(row.campaign.id),
                            "name": row.campaign.name,
                            "status": row.campaign.status.name,
                            "channel_type": row.campaign.advertising_channel_type.name,
                            "channel_sub_type": row.campaign.advertising_channel_sub_type.name,
                            "bidding_strategy_type": row.campaign.bidding_strategy_type.name,
                            **_campaign_schedule(row.campaign),
                            "daily_budget": round(row.campaign_budget.amount_micros / 1_000_000, 2),
                            "currency": row.customer.currency_code,
                            "account_id": _cid,
                            "account_name": row.customer.descriptive_name,
                        },
                    )
                    # Same saving as the single-account path, but it
                    # compounds here: three operations per CHILD
                    # account, every one of which was spent even when
                    # the child returned no campaigns.
                    if not child_campaigns:
                        continue
                    evidence = _read_objectives(ga, child_id)
                    all_campaigns.extend(
                        _with_objective(c, evidence) for c in child_campaigns
                    )
                except Exception as child_exc:
                    logger.warning("get_campaigns: skipping child %s: %s", child_id, child_exc)
                    child_errors.append(f"{child_id}: {_friendly_ga_error(child_exc)}")

            # SKIPPING EVERY CHILD IS A FAILURE, NOT AN EMPTY MANAGER.
            #
            # Each child that raised was logged and stepped over, which is
            # right when the others answered: one revoked account must not
            # cost the caller the rest of the tree. But when NOT ONE child
            # answered and at least one of them failed, the only thing left to
            # return was `{"campaigns": []}` — indistinguishable, to every
            # caller, from a manager whose children genuinely have no
            # campaigns. Downstream that silence became a page with no
            # status, no objective and no campaign-to-date, and no way to
            # learn why. The errors are already in hand; they are reported.
            if not all_campaigns and child_errors:
                return {"status": "error", "campaigns": [], "error": (
                    f"No campaigns could be read for any account under manager "
                    f"{customer_id}. {'; '.join(child_errors[:3])}"
                    + (f" (+{len(child_errors) - 3} more)" if len(child_errors) > 3 else "")
                )}
            return {"status": "ok", "campaigns": all_campaigns,
                    "is_mcc": True, "mcc_id": customer_id}

        client = _build_client(refresh_token, customer_id, login_customer_id)
        sent_login = getattr(client, "venxr_login_customer_id", "")
        ga = client.get_service("GoogleAdsService")
        campaigns = _fetch(
            ga, customer_id, ", customer.id",
            lambda row: {
                # account_id included on every row (not just via the call's own
                # customer_id arg) so rows from several accounts can be merged
                # into one bulk result without losing which account each belongs to.
                "account_id": str(row.customer.id),
                "id": str(row.campaign.id), "name": row.campaign.name,
                "status": row.campaign.status.name,
                "channel_type": row.campaign.advertising_channel_type.name,
                "channel_sub_type": row.campaign.advertising_channel_sub_type.name,
                "bidding_strategy_type": row.campaign.bidding_strategy_type.name,
                **_campaign_schedule(row.campaign),
                "daily_budget": round(row.campaign_budget.amount_micros / 1_000_000, 2),
                "currency": row.customer.currency_code,
            },
        )
        # THREE OPERATIONS PER ACCOUNT, so do not spend them on nothing. A
        # name-filtered call that matches no campaigns, or an account with
        # none, has nothing to label — and this runs on every get_campaigns,
        # against a daily operation cap.
        _log_ga_call("get_campaigns", customer_id=customer_id,
                     login_customer_id=sent_login, rows=len(campaigns))
        if not campaigns:
            # EXPLICITLY EMPTY, NOT MERELY EMPTY. `status` is what lets a
            # caller tell "this account has no campaigns" from "the call
            # failed and you are holding the remains" — the two used to be the
            # same `{"campaigns": []}`, and the difference is the whole bug.
            return {"status": "ok", "campaigns": []}
        evidence = _read_objectives(ga, customer_id)
        return {"status": "ok",
                "campaigns": [_with_objective(c, evidence) for c in campaigns]}
    except Exception as e:
        _log_ga_call("get_campaigns", customer_id=customer_id, exc=e)
        details = ga_error_details(e)
        return {
            "status": "error",
            # `error` stays exactly where every existing caller looks for it.
            "error": _friendly_ga_error(e),
            "error_code": details["error_code"],
            "request_id": details["request_id"],
            "campaigns": [],
        }


def _sync_get_campaign(refresh_token: str, customer_id: str, campaign_id: str, login_customer_id: str = None) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        ga = client.get_service("GoogleAdsService")
        query = f"""
            SELECT
              campaign.id, campaign.name, campaign.status,
              campaign.advertising_channel_type, campaign.bidding_strategy_type,
              campaign.maximize_conversion_value.target_roas,
              campaign.target_roas.target_roas,
              campaign.maximize_conversions.target_cpa_micros,
              campaign.target_cpa.target_cpa_micros,
              campaign.start_date_time, campaign.end_date_time,
              campaign_budget.amount_micros, customer.currency_code
            FROM campaign WHERE campaign.id = {campaign_id} LIMIT 1
        """
        for row in ga.search(customer_id=customer_id, query=query):
            c = row.campaign
            mcv_roas = float(c.maximize_conversion_value.target_roas or 0.0)
            troas = float(c.target_roas.target_roas or 0.0)
            return {
                # account_id: customer_id is already the function argument used
                # to scope this query (ga.search(customer_id=...)) — no GAQL
                # change needed, just thread it into the output, matching the
                # pattern _sync_get_campaigns already uses for its bulk rows.
                "account_id": str(customer_id),
                "id": str(c.id), "name": c.name, "status": c.status.name,
                "channel_type": c.advertising_channel_type.name,
                "bidding_strategy_type": c.bidding_strategy_type.name,
                "maximize_conversion_value_target_roas": (
                    mcv_roas if mcv_roas > 0 else None
                ),
                "target_roas": troas if troas > 0 else None,
                "maximize_conversions_target_cpa_micros": (
                    int(c.maximize_conversions.target_cpa_micros)
                    if c.maximize_conversions.target_cpa_micros else None
                ),
                "target_cpa_micros": (
                    int(c.target_cpa.target_cpa_micros)
                    if c.target_cpa.target_cpa_micros else None
                ),
                "start_date": c.start_date_time, "end_date": c.end_date_time,
                "daily_budget": round(row.campaign_budget.amount_micros / 1_000_000, 2),
                "currency": row.customer.currency_code,
            }
        return {"error": f"Campaign {campaign_id} not found"}
    except Exception as e:
        logger.error("get_campaign error: %s", e)
        return {"error": _friendly_ga_error(e)}

def _sync_get_campaign_budget(refresh_token: str, customer_id: str, campaign_id: str, login_customer_id: str = None) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        ga = client.get_service("GoogleAdsService")
        query = f"""
            SELECT
              campaign_budget.id, campaign_budget.name, campaign_budget.amount_micros,
              campaign_budget.status, campaign_budget.delivery_method,
              campaign_budget.period, campaign_budget.explicitly_shared
            FROM campaign_budget WHERE campaign.id = {campaign_id} LIMIT 1
        """
        for row in ga.search(customer_id=customer_id, query=query):
            b = row.campaign_budget
            return {
                # campaign_id/account_id: both already function arguments used
                # to scope this query (WHERE campaign.id = ..., customer_id=...)
                # — thread them into the output rather than adding to GAQL.
                "campaign_id": str(campaign_id),
                "account_id": str(customer_id),
                "id": str(b.id), "name": b.name,
                "amount": round(b.amount_micros / 1_000_000, 2),
                "amount_micros": b.amount_micros,
                "status": b.status.name, "delivery_method": b.delivery_method.name,
                "period": b.period.name, "explicitly_shared": b.explicitly_shared,
            }
        return {"error": f"Budget for campaign {campaign_id} not found"}
    except Exception as e:
        logger.error("get_campaign_budget error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_get_campaign_status(refresh_token: str, customer_id: str, campaign_id: str, login_customer_id: str = None) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        ga = client.get_service("GoogleAdsService")
        query = f"SELECT campaign.id, campaign.name, campaign.status FROM campaign WHERE campaign.id = {campaign_id} LIMIT 1"
        for row in ga.search(customer_id=customer_id, query=query):
            return {
                "id": str(row.campaign.id), "name": row.campaign.name, "status": row.campaign.status.name,
                # account_id: customer_id already scopes this query; thread it
                # through rather than adding a GAQL field for a low-priority add.
                "account_id": str(customer_id),
            }
        return {"error": f"Campaign {campaign_id} not found"}
    except Exception as e:
        logger.error("get_campaign_status error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _manager_create_blocked(customer_id: str) -> str | None:
    """Campaigns cannot be created on a manager (MCC) account.

    Live 2026-07-20 customer 6164217342 (empty MCC): budget mutate OK, then
    MutateCampaigns → OPERATION_NOT_PERMITTED_FOR_CONTEXT on operations[0].
    validate_only confirmed every SEARCH/bidding/network variant fails on the
    MCC and passes on client 9938139252.
    """
    info = _account_cache.get(str(customer_id) or "") or {}
    if info.get("is_manager"):
        return (
            f"Customer {customer_id} is a manager (MCC) account. Google Ads does "
            "not allow creating campaigns on manager accounts — choose a client "
            "account under this MCC instead."
        )
    return None


def _sync_create_campaign(
    refresh_token: str, customer_id: str, name: str, budget_amount_micros: int,
    advertising_channel_type: str = "SEARCH", status: str = "PAUSED",
    start_date: str = None, end_date: str = None,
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
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        blocked = _manager_create_blocked(customer_id)
        if blocked:
            return {"error": blocked}
        budget_svc = client.get_service("CampaignBudgetService")
        campaign_svc = client.get_service("CampaignService")

        budget_op = client.get_type("CampaignBudgetOperation")
        budget_op.create.name = f"Budget for {name} {int(time.time())}"
        budget_op.create.delivery_method = client.enums.BudgetDeliveryMethodEnum.STANDARD
        budget_op.create.explicitly_shared = False
        # Budget type mirrors Google Ads Manager's "Select budget type":
        #   DAILY  -> average daily budget  (period defaults to DAILY, amount_micros)
        #   TOTAL  -> campaign total budget (period=CUSTOM_PERIOD, total_amount_micros;
        #             requires the campaign to carry start/end dates — enforced upstream)
        # Verified via validate-only mutate that CUSTOM_PERIOD is accepted for SEARCH,
        # DEMAND_GEN and SHOPPING, and rejected (INVALID_PERIOD) for DISPLAY. The schema
        # only offers TOTAL for the accepted channels.
        if str(budget_type).upper() == "TOTAL":
            budget_op.create.period = client.enums.BudgetPeriodEnum.CUSTOM_PERIOD
            budget_op.create.total_amount_micros = budget_amount_micros
        else:
            budget_op.create.amount_micros = budget_amount_micros
        budget_rn = budget_svc.mutate_campaign_budgets(customer_id=customer_id, operations=[budget_op]).results[0].resource_name

        campaign_op = client.get_type("CampaignOperation")
        c = campaign_op.create
        c.name = name
        act = advertising_channel_type.upper()
        if act == "VIDEO":
            return {
                "error": (
                    "Google Ads API cannot create Video campaigns. "
                    "Use Demand Gen with ad format VIDEO for YouTube creatives."
                )
            }
        c.advertising_channel_type = client.enums.AdvertisingChannelTypeEnum[act]
        c.status = client.enums.CampaignStatusEnum[status]
        c.campaign_budget = budget_rn

        if advertising_channel_sub_type:
            c.advertising_channel_sub_type = client.enums.AdvertisingChannelSubTypeEnum[advertising_channel_sub_type.upper()]

        if act == "SHOPPING":
            c.shopping_setting.merchant_id = int(merchant_id)
            c.shopping_setting.feed_label = feed_label.upper()
            if campaign_priority is not None:
                c.shopping_setting.campaign_priority = campaign_priority

        elif act == "DISPLAY" and merchant_id:
            # Display Dynamic Remarketing: link Merchant Center feed so Google can
            # dynamically populate RDAs with products the visitor previously viewed.
            c.shopping_setting.merchant_id = int(merchant_id)
            if feed_label:
                c.shopping_setting.feed_label = feed_label.upper()

        elif act == "MULTI_CHANNEL":
            c.app_campaign_setting.app_id = app_id
            c.app_campaign_setting.app_store = client.enums.AppCampaignAppStoreEnum[app_store.upper()]
            c.app_campaign_setting.bidding_strategy_goal_type = client.enums.AppCampaignBiddingStrategyGoalTypeEnum[app_bidding_goal.upper()]
            # App campaigns require a campaign-level bidding strategy
            goal = (app_bidding_goal or "").upper()
            if "ROAS" in goal:
                if target_roas is not None:
                    c.target_roas.target_roas = target_roas
                else:
                    c._pb.target_roas.SetInParent()
            else:
                if target_cpa_micros is not None:
                    c.target_cpa.target_cpa_micros = target_cpa_micros
                else:
                    c._pb.target_cpa.SetInParent()

        if act != "MULTI_CHANNEL":
            bs = bidding_strategy.upper()
            # Auto-infer strategy from supplied target params when left at default
            if bs == "MANUAL_CPC":
                if target_cpa_micros is not None:
                    bs = "TARGET_CPA"
                elif target_roas is not None:
                    bs = "TARGET_ROAS"
                elif target_spend_micros is not None:
                    bs = "MAXIMIZE_CLICKS"

            if bs == "MANUAL_CPC":
                c.manual_cpc.enhanced_cpc_enabled = False
            elif bs == "ENHANCED_CPC":
                c.manual_cpc.enhanced_cpc_enabled = True
            elif bs == "TARGET_CPA":
                if target_cpa_micros is None:
                    return {"error": "target_cpa_micros is required for TARGET_CPA bidding strategy"}
                c.target_cpa.target_cpa_micros = target_cpa_micros
            elif bs == "TARGET_ROAS":
                if target_roas is None:
                    return {"error": "target_roas is required for TARGET_ROAS bidding strategy (e.g. 3.5 = 350% ROAS)"}
                c._pb.target_roas.target_roas = float(target_roas)
            elif bs == "MAXIMIZE_CONVERSIONS":
                if target_cpa_micros is not None:
                    c.maximize_conversions.target_cpa_micros = target_cpa_micros
                else:
                    # No target CPA — still must mark the strategy field as present in proto
                    c._pb.maximize_conversions.SetInParent()
            elif bs == "MAXIMIZE_CONVERSION_VALUE":
                if target_roas is not None:
                    # Set via _pb (same pattern as PMax create). Wrapper assign
                    # serializes in probes, but Display create has been observed
                    # to land without a target in Ads Manager (2026-07-22) —
                    # readback+update below is the belt for that.
                    c._pb.maximize_conversion_value.target_roas = float(target_roas)
                else:
                    # No target ROAS — still must mark the strategy field as present in proto
                    c._pb.maximize_conversion_value.SetInParent()
            elif bs in ("MAXIMIZE_CLICKS", "TARGET_SPEND"):
                # "Maximize clicks" is the TargetSpend strategy in the Google Ads
                # API — there is no MaximizeClicks type/field. An empty TargetSpend
                # is a valid Maximize-clicks campaign (no conversion tracking
                # needed). target_spend_micros is deprecated; a max-CPC limit uses
                # cpc_bid_ceiling_micros.
                c._pb.target_spend.SetInParent()
                if target_spend_micros is not None:
                    c.target_spend.cpc_bid_ceiling_micros = target_spend_micros
            elif bs == "TARGET_IMPRESSION_SHARE":
                # Search-only (live-verified 2026-07-20). All three fields required.
                loc = (target_impression_share_location or "").upper()
                if loc not in (
                    "ANYWHERE_ON_PAGE", "TOP_OF_PAGE", "ABSOLUTE_TOP_OF_PAGE",
                ):
                    return {
                        "error": (
                            "target_impression_share_location is required for "
                            "TARGET_IMPRESSION_SHARE: ANYWHERE_ON_PAGE | "
                            "TOP_OF_PAGE | ABSOLUTE_TOP_OF_PAGE"
                        )
                    }
                if location_fraction_micros is None:
                    return {
                        "error": (
                            "location_fraction_micros is required for "
                            "TARGET_IMPRESSION_SHARE (1% = 10000)"
                        )
                    }
                ceiling = cpc_bid_ceiling_micros
                if ceiling is None and target_spend_micros is not None:
                    ceiling = target_spend_micros
                if ceiling is None:
                    return {
                        "error": (
                            "cpc_bid_ceiling_micros is required for "
                            "TARGET_IMPRESSION_SHARE"
                        )
                    }
                c.target_impression_share.location = (
                    client.enums.TargetImpressionShareLocationEnum[loc]
                )
                c.target_impression_share.location_fraction_micros = int(
                    location_fraction_micros
                )
                c.target_impression_share.cpc_bid_ceiling_micros = int(ceiling)
            else:
                return {"error": f"Unsupported bidding_strategy '{bidding_strategy}'. Use: MANUAL_CPC, ENHANCED_CPC, TARGET_CPA, TARGET_ROAS, MAXIMIZE_CONVERSIONS, MAXIMIZE_CONVERSION_VALUE, MAXIMIZE_CLICKS, TARGET_IMPRESSION_SHARE"}

        _set_eu_political_advertising(client, c, contains_eu_political_advertising)
        # Campaign schedule. In the google-ads v24 library the Campaign proto
        # fields are `start_date_time` / `end_date_time` (verified via proto
        # introspection) and they are full DATETIME strings: Google requires the
        # start to be the beginning of the day (00:00:00) and the end to be the
        # end of the day (23:59:59) — otherwise DATE_RANGE_ERROR_END_TIME_MUST_BE_
        # THE_END_OF_A_DAY. We receive date-only "YYYY-MM-DD" and append the time.
        if start_date:
            c.start_date_time = f"{str(start_date)[:10]} 00:00:00"
        if end_date:
            c.end_date_time = f"{str(end_date)[:10]} 23:59:59"

        # AI Max for Search (Google Ads Manager's "AI Max"). SEARCH ONLY — the
        # API rejects enable_ai_max for every other channel (ENUM_VALUE_NOT_
        # PERMITTED / OPERATION_NOT_PERMITTED_FOR_CONTEXT, verified via validate-
        # only). Enabling it turns on the master toggle plus the two asset
        # automations Manager checks by default: Text customization and Final
        # URL expansion.
        if enable_ai_max and act == "SEARCH":
            c.ai_max_setting.enable_ai_max = True
            for _aa_type in ("TEXT_ASSET_AUTOMATION", "FINAL_URL_EXPANSION_TEXT_ASSET_AUTOMATION"):
                c.asset_automation_settings.append({
                    "asset_automation_type": client.enums.AssetAutomationTypeEnum[_aa_type],
                    "asset_automation_status": client.enums.AssetAutomationStatusEnum.OPTED_IN,
                })

        rn = None
        used_bs = (
            bidding_strategy if act != "MULTI_CHANNEL" else app_bidding_goal
        )
        try:
            rn = campaign_svc.mutate_campaigns(
                customer_id=customer_id, operations=[campaign_op],
            ).results[0].resource_name
        except Exception as mutate_exc:
            # Display TARGET_ROAS is often conversion-gated; fall back to
            # Maximize Conversion Value + nested target (standard Target ROAS
            # behavior per Google Ads API docs) so create still succeeds.
            if (
                act == "DISPLAY"
                and str(bidding_strategy).upper() == "TARGET_ROAS"
                and target_roas is not None
                and _is_roas_conversion_gate(mutate_exc)
            ):
                logger.warning(
                    "create_campaign: TARGET_ROAS gated for Display — "
                    "falling back to MAXIMIZE_CONVERSION_VALUE + target_roas: %s",
                    _friendly_ga_error(mutate_exc),
                )
                c._pb.ClearField("campaign_bidding_strategy")
                c._pb.maximize_conversion_value.target_roas = float(target_roas)
                used_bs = "MAXIMIZE_CONVERSION_VALUE"
                try:
                    rn = campaign_svc.mutate_campaigns(
                        customer_id=customer_id, operations=[campaign_op],
                    ).results[0].resource_name
                except Exception as retry_exc:
                    logger.error("create_campaign fallback error: %s", retry_exc)
                    return {"error": _friendly_ga_error(retry_exc)}
            else:
                logger.error("create_campaign error: %s", mutate_exc)
                return {"error": _friendly_ga_error(mutate_exc)}

        out = {
            "success": True,
            "resource_name": rn,
            "bidding_strategy": used_bs,
        }
        # Confirm optional target actually stuck (Manager visibility).
        if act != "MULTI_CHANNEL" and target_roas is not None:
            wanted = float(target_roas)
            stuck = None
            if str(used_bs).upper() == "MAXIMIZE_CONVERSION_VALUE":
                stuck = _ensure_maximize_conversion_value_target_roas(
                    client, customer_id, rn, wanted,
                )
            elif str(used_bs).upper() == "TARGET_ROAS":
                stuck = _read_campaign_target_roas(client, customer_id, rn)
                if stuck is None or abs(float(stuck) - wanted) > 1e-9:
                    # Force nested maximize path if embedded didn't stick.
                    stuck = _ensure_maximize_conversion_value_target_roas(
                        client, customer_id, rn, wanted,
                    )
                    if stuck is not None:
                        used_bs = "MAXIMIZE_CONVERSION_VALUE"
                        out["bidding_strategy"] = used_bs
            if stuck is not None:
                out["target_roas"] = stuck
                out["target_roas_percent"] = round(float(stuck) * 100, 4)
            if stuck is None or abs(float(stuck or 0) - wanted) > 1e-9:
                out["target_roas_warning"] = (
                    "Target ROAS was sent but did not persist on the campaign. "
                    "Check conversion-value tracking / eligibility in Ads Manager, "
                    "or set the target manually under Settings → Bidding."
                )
            else:
                out["target_roas_ui_hint"] = (
                    "In Ads Manager open this campaign → Settings → Bidding. "
                    "Display does not show Target ROAS in the campaigns table "
                    "(Avg. Target ROAS column is Search/Shopping/PMax only)."
                )
        return out
    except Exception as e:
        logger.error("create_campaign error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_update_campaign(
    refresh_token: str, customer_id: str, campaign_id: str,
    name: str = None, status: str = None, end_date: str = None,
    login_customer_id: str = None,
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        campaign_svc = client.get_service("CampaignService")
        ga = client.get_service("GoogleAdsService")

        op = client.get_type("CampaignOperation")
        op.update.resource_name = ga.campaign_path(customer_id, campaign_id)
        fields = []
        if name is not None:
            op.update.name = name
            fields.append("name")
        if status is not None:
            op.update.status = client.enums.CampaignStatusEnum[status]
            fields.append("status")
        if end_date is not None:
            # Must be the end of the day (23:59:59) — see _sync_create_campaign.
            op.update.end_date_time = f"{str(end_date)[:10]} 23:59:59"
            fields.append("end_date_time")
        op.update_mask.CopyFrom(_mask(*fields))
        campaign_svc.mutate_campaigns(customer_id=customer_id, operations=[op])
        return {"success": True, "campaign_id": campaign_id}
    except Exception as e:
        logger.error("update_campaign error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_pause_campaign(refresh_token: str, customer_id: str, campaign_id: str, login_customer_id: str = None) -> dict:
    return _sync_update_campaign(refresh_token, customer_id, campaign_id, status="PAUSED", login_customer_id=login_customer_id)


def _sync_enable_campaign(refresh_token: str, customer_id: str, campaign_id: str, login_customer_id: str = None) -> dict:
    return _sync_update_campaign(refresh_token, customer_id, campaign_id, status="ENABLED", login_customer_id=login_customer_id)


def _sync_remove_campaign(refresh_token: str, customer_id: str, campaign_id: str, login_customer_id: str = None) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        campaign_svc = client.get_service("CampaignService")
        ga = client.get_service("GoogleAdsService")
        op = client.get_type("CampaignOperation")
        op.remove = ga.campaign_path(customer_id, campaign_id)
        campaign_svc.mutate_campaigns(customer_id=customer_id, operations=[op])
        return {"success": True, "campaign_id": campaign_id}
    except Exception as e:
        logger.error("remove_campaign error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_update_campaign_budget(
    refresh_token: str, customer_id: str, campaign_budget_id: str, amount_micros: int,
    login_customer_id: str = None,
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        budget_svc = client.get_service("CampaignBudgetService")
        ga = client.get_service("GoogleAdsService")
        op = client.get_type("CampaignBudgetOperation")
        op.update.resource_name = ga.campaign_budget_path(customer_id, campaign_budget_id)
        op.update.amount_micros = amount_micros
        op.update_mask.CopyFrom(_mask("amount_micros"))
        budget_svc.mutate_campaign_budgets(customer_id=customer_id, operations=[op])
        return {"success": True, "campaign_budget_id": campaign_budget_id, "new_amount_micros": amount_micros}
    except Exception as e:
        logger.error("update_campaign_budget error: %s", e)
        return {"error": _friendly_ga_error(e)}


# ================================================================
# AD GROUP TOOLS
# ================================================================

def _sync_get_ad_groups(refresh_token: str, customer_id: str, campaign_id: str = None, name_filter: str = None, login_customer_id: str = None) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        ga = client.get_service("GoogleAdsService")

        def _run(name_clause: str) -> list[dict]:
            where = "WHERE ad_group.status != 'REMOVED'"
            if campaign_id:
                where += f" AND campaign.id = {campaign_id}"
            where += name_clause
            query = f"""
                SELECT
                  customer.id, ad_group.id, ad_group.name, ad_group.status,
                  ad_group.type,
                  campaign.id, campaign.name, campaign.advertising_channel_type
                FROM ad_group {where}
            """
            return [
                {
                    "account_id": str(row.customer.id),
                    "id": str(row.ad_group.id), "name": row.ad_group.name,
                    "status": row.ad_group.status.name,
                    "type": row.ad_group.type_.name,
                    "ad_group_type": row.ad_group.type_.name,
                    "campaign_id": str(row.campaign.id),
                    "campaign_name": row.campaign.name,
                    "advertising_channel_type": row.campaign.advertising_channel_type.name,
                    "channel_type": row.campaign.advertising_channel_type.name,
                }
                for row in ga.search(customer_id=customer_id, query=query)
            ]

        if not name_filter:
            return {"ad_groups": _run("")}
        # Resolution: EXACT match first, fall back to partial (LIKE).
        esc = _gaql_str(name_filter)
        ad_groups = _run(f" AND ad_group.name = '{esc}'")
        if not ad_groups:
            ad_groups = _run(f" AND ad_group.name LIKE '%{esc}%'")
        return {"ad_groups": ad_groups}
    except Exception as e:
        logger.error("get_ad_groups error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_get_asset_groups(refresh_token: str, customer_id: str, campaign_id: str = None, login_customer_id: str = None) -> dict:
    """Performance Max asset groups — the `asset_group` resource's PMax
    equivalent of an ad group. Identity/status only (id, name, status, parent
    campaign), mirroring `_sync_get_ad_groups` exactly; no metrics columns."""
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        ga = client.get_service("GoogleAdsService")
        where = "WHERE asset_group.status != 'REMOVED'"
        if campaign_id:
            where += f" AND campaign.id = {campaign_id}"
        query = f"""
            SELECT
              customer.id, asset_group.id, asset_group.name, asset_group.status,
              campaign.id, campaign.name, campaign.advertising_channel_type
            FROM asset_group {where}
        """
        asset_groups = [
            {
                "account_id": str(row.customer.id),
                "id": str(row.asset_group.id), "name": row.asset_group.name,
                "status": row.asset_group.status.name,
                "campaign_id": str(row.campaign.id),
                "campaign_name": row.campaign.name,
                "advertising_channel_type": row.campaign.advertising_channel_type.name,
                "channel_type": row.campaign.advertising_channel_type.name,
            }
            for row in ga.search(customer_id=customer_id, query=query)
        ]
        return {"asset_groups": asset_groups}
    except Exception as e:
        logger.error("get_asset_groups error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_get_ad_group(refresh_token: str, customer_id: str, ad_group_id: str, login_customer_id: str = None) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        ga = client.get_service("GoogleAdsService")
        query = f"""
            SELECT
              ad_group.id, ad_group.name, ad_group.status, ad_group.type,
              ad_group.cpc_bid_micros, campaign.id, campaign.name,
              campaign.advertising_channel_type
            FROM ad_group WHERE ad_group.id = {ad_group_id} LIMIT 1
        """
        for row in ga.search(customer_id=customer_id, query=query):
            ag = row.ad_group
            ch = row.campaign.advertising_channel_type.name
            return {
                "id": str(ag.id), "name": ag.name, "status": ag.status.name,
                "type": ag.type_.name,
                "ad_group_type": ag.type_.name,
                "cpc_bid_usd": round(ag.cpc_bid_micros / 1_000_000, 2),
                "campaign_id": str(row.campaign.id), "campaign_name": row.campaign.name,
                "advertising_channel_type": ch,
                "channel_type": ch,
                # account_id: customer_id already scopes this query — thread it
                # through rather than adding customer.id to the GAQL SELECT,
                # matching the zero-cost pattern used for the campaign tools.
                "account_id": str(customer_id),
            }
        return {"error": f"Ad group {ad_group_id} not found"}
    except Exception as e:
        logger.error("get_ad_group error: %s", e)
        return {"error": _friendly_ga_error(e)}


_DEMAND_GEN_AD_GROUP_TYPES = {
    "DEMAND_GEN_MULTI_FORMAT_AD_GROUP",
    "DEMAND_GEN_PRODUCT_ADS",
    "UNSPECIFIED",  # let API infer type from the parent campaign
    "",
}

# API v24+ expects sentence-case strings for call_to_action_text (enum was removed in v24)
_CTA_MAP = {
    "LEARN_MORE": "Learn more",
    "SHOP_NOW": "Shop now",
    "SIGN_UP": "Sign up",
    "SUBSCRIBE": "Subscribe",
    "BOOK_NOW": "Book now",
    "DOWNLOAD": "Download",
    "GET_QUOTE": "Get quote",
    "APPLY_NOW": "Apply now",
    "GET_INFO": "Get info",
    "CONTACT_US": "Contact us",
    "ORDER_NOW": "Order now",
    "GET_OFFER": "Get offer",
    "REGISTER": "Register",
    "GET_STARTED": "Get started",
    "JOIN_NOW": "Join now",
    "REQUEST_DEMO": "Request a demo",
}

# Demand Gen Carousel per-card CTA (DemandGenCarouselCardAsset.call_to_action_text,
# a plain string). Manager shows the same 12-value set as the Image ad — distinct
# from the legacy _CTA_MAP above, which is missing Donate now / See more / Visit
# site and carries extra values Manager never surfaces. enum-key OR sentence-case
# accepted; the canonical sentence-case string is what gets stored.
_CAROUSEL_CTA_MAP = {
    "APPLY_NOW": "Apply now",
    "BOOK_NOW": "Book now",
    "CONTACT_US": "Contact us",
    "DONATE_NOW": "Donate now",
    "DOWNLOAD": "Download",
    "GET_QUOTE": "Get quote",
    "LEARN_MORE": "Learn more",
    "SEE_MORE": "See more",
    "SHOP_NOW": "Shop now",
    "SIGN_UP": "Sign up",
    "SUBSCRIBE": "Subscribe",
    "VISIT_SITE": "Visit site",
}

_DG_CHANNEL_FLAG = {
    "DISPLAY": "display",
    "GMAIL": "gmail",
    "DISCOVER": "discover",
    "YOUTUBE_IN_FEED": "youtube_in_feed",
    "YOUTUBE_IN_STREAM": "youtube_in_stream",
    "YOUTUBE_SHORTS": "youtube_shorts",
}


def _sync_create_ad_group(
    refresh_token: str, customer_id: str, campaign_id: str, name: str,
    ad_group_type: str,
    cpc_bid_micros: int = None, status: str = "PAUSED",
    channel_strategy: str = None,
    selected_channels: list = None,
    optimized_targeting_enabled: bool = None,
    exclude_demographic_expansion: bool = None,
    target_cpa_micros: int = None,
    target_roas: float = None,
    login_customer_id: str = None,
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        svc = client.get_service("AdGroupService")
        ga = client.get_service("GoogleAdsService")
        op = client.get_type("AdGroupOperation")
        ag = op.create
        ag.name = name
        ag.status = client.enums.AdGroupStatusEnum[status]
        ag.campaign = ga.campaign_path(customer_id, campaign_id)
        ag_type = (ad_group_type or "").upper()
        if ag_type not in _DEMAND_GEN_AD_GROUP_TYPES:
            ag.type_ = client.enums.AdGroupTypeEnum[ag_type]
        # Omit cpc_bid_micros → campaign bidding default (not a fake $1 bid).
        if cpc_bid_micros is not None:
            ag.cpc_bid_micros = int(cpc_bid_micros)
        if target_cpa_micros is not None:
            ag.target_cpa_micros = int(target_cpa_micros)
        if target_roas is not None:
            ag.target_roas = float(target_roas)
        if optimized_targeting_enabled is not None:
            ag.optimized_targeting_enabled = bool(optimized_targeting_enabled)
        if exclude_demographic_expansion is not None:
            ag.exclude_demographic_expansion = bool(exclude_demographic_expansion)

        # Demand Gen channel controls (oneof strategy vs selected_channels).
        strat = (channel_strategy or "").upper() or None
        sel = [str(x).upper() for x in (selected_channels or []) if str(x).strip()]
        if strat and sel:
            return {
                "error": (
                    "Pass channel_strategy OR selected_channels, not both "
                    "(Demand Gen channel_controls oneof)."
                )
            }
        if strat in ("ALL_CHANNELS", "ALL_OWNED_AND_OPERATED_CHANNELS"):
            ag.demand_gen_ad_group_settings.channel_controls.channel_strategy = (
                client.enums.DemandGenChannelStrategyEnum[strat]
            )
        elif sel:
            sc = ag.demand_gen_ad_group_settings.channel_controls.selected_channels
            for ch in sel:
                attr = _DG_CHANNEL_FLAG.get(ch)
                if not attr:
                    return {
                        "error": (
                            f"Invalid selected channel '{ch}'. Use: "
                            + ", ".join(sorted(_DG_CHANNEL_FLAG))
                        )
                    }
                setattr(sc, attr, True)

        rn = svc.mutate_ad_groups(
            customer_id=customer_id, operations=[op],
        ).results[0].resource_name
        return {"success": True, "resource_name": rn}
    except Exception as e:
        logger.error("create_ad_group error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_update_ad_group(
    refresh_token: str, customer_id: str, ad_group_id: str,
    name: str = None, status: str = None, cpc_bid_micros: int = None,
    login_customer_id: str = None,
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        svc = client.get_service("AdGroupService")
        ga = client.get_service("GoogleAdsService")
        op = client.get_type("AdGroupOperation")
        op.update.resource_name = ga.ad_group_path(customer_id, ad_group_id)
        fields = []
        if name is not None:
            op.update.name = name
            fields.append("name")
        if status is not None:
            op.update.status = client.enums.AdGroupStatusEnum[status]
            fields.append("status")
        if cpc_bid_micros is not None:
            op.update.cpc_bid_micros = cpc_bid_micros
            fields.append("cpc_bid_micros")
        op.update_mask.CopyFrom(_mask(*fields))
        svc.mutate_ad_groups(customer_id=customer_id, operations=[op])
        return {"success": True, "ad_group_id": ad_group_id}
    except Exception as e:
        logger.error("update_ad_group error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_pause_ad_group(refresh_token: str, customer_id: str, ad_group_id: str, login_customer_id: str = None) -> dict:
    return _sync_update_ad_group(refresh_token, customer_id, ad_group_id, status="PAUSED", login_customer_id=login_customer_id)


def _sync_enable_ad_group(refresh_token: str, customer_id: str, ad_group_id: str, login_customer_id: str = None) -> dict:
    return _sync_update_ad_group(refresh_token, customer_id, ad_group_id, status="ENABLED", login_customer_id=login_customer_id)


def _sync_remove_ad_group(refresh_token: str, customer_id: str, ad_group_id: str, login_customer_id: str = None) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        svc = client.get_service("AdGroupService")
        ga = client.get_service("GoogleAdsService")
        op = client.get_type("AdGroupOperation")
        op.remove = ga.ad_group_path(customer_id, ad_group_id)
        svc.mutate_ad_groups(customer_id=customer_id, operations=[op])
        return {"success": True, "ad_group_id": ad_group_id}
    except Exception as e:
        logger.error("remove_ad_group error: %s", e)
        return {"error": _friendly_ga_error(e)}


# ================================================================
# ADS & CREATIVES
# ================================================================

def _sync_list_ads(refresh_token: str, customer_id: str, ad_group_id: str = None, name_filter: str = None, login_customer_id: str = None) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        ga = client.get_service("GoogleAdsService")

        def _run(name_clause: str) -> list[dict]:
            where = f"WHERE ad_group.id = {ad_group_id}" if ad_group_id else "WHERE ad_group_ad.status != 'REMOVED'"
            where += name_clause
            query = f"""
                SELECT
                  customer.id, ad_group_ad.ad.id, ad_group_ad.ad.name, ad_group_ad.ad.type,
                  ad_group_ad.status, ad_group.id, ad_group.name,
                  campaign.id, campaign.name
                FROM ad_group_ad {where}
            """
            return [
                {
                    "account_id": str(row.customer.id),
                    "id": str(row.ad_group_ad.ad.id), "name": row.ad_group_ad.ad.name,
                    "type": row.ad_group_ad.ad.type_.name, "status": row.ad_group_ad.status.name,
                    "ad_group_id": str(row.ad_group.id), "ad_group_name": row.ad_group.name,
                    "campaign_id": str(row.campaign.id), "campaign_name": row.campaign.name,
                }
                for row in ga.search(customer_id=customer_id, query=query)
            ]

        if not name_filter:
            return {"ads": _run("")}
        # Resolution: EXACT match first, fall back to partial (LIKE).
        esc = _gaql_str(name_filter)
        ads = _run(f" AND ad_group_ad.ad.name = '{esc}'")
        if not ads:
            ads = _run(f" AND ad_group_ad.ad.name LIKE '%{esc}%'")
        where = f"WHERE ad_group.id = {ad_group_id}" if ad_group_id else "WHERE ad_group_ad.status != 'REMOVED'"
        query = f"""
            SELECT
              ad_group_ad.ad.id, ad_group_ad.ad.name, ad_group_ad.ad.type,
              ad_group_ad.ad.responsive_search_ad.headlines,
              ad_group_ad.ad.expanded_text_ad.headline_part1,
              ad_group_ad.status, ad_group.id, ad_group.name
            FROM ad_group_ad {where}
        """
        ads = []
        for row in ga.search(customer_id=customer_id, query=query):
            ad = row.ad_group_ad.ad
            ads.append({
                "id": str(ad.id),
                "name": _ad_display_name(ad),
                "type": ad.type_.name, "status": row.ad_group_ad.status.name,
                "ad_group_id": str(row.ad_group.id), "ad_group_name": row.ad_group.name,
            })
        return {"ads": ads}
    except Exception as e:
        logger.error("list_ads error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_get_ad(refresh_token: str, customer_id: str, ad_group_id: str, ad_id: str, login_customer_id: str = None) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        ga = client.get_service("GoogleAdsService")
        # customer.id / campaign.id / campaign.name added for parity with
        # _sync_list_ads (which already selects these — same field names,
        # proven to work on this resource), so a single-ad lookup carries the
        # same parent ids as the bulk list does.
        query = f"""
            SELECT
              ad_group_ad.ad.id, ad_group_ad.ad.name, ad_group_ad.ad.type,
              ad_group_ad.ad.final_urls, ad_group_ad.status,
              ad_group_ad.ad.responsive_search_ad.headlines,
              ad_group_ad.ad.responsive_search_ad.descriptions,
              customer.id, campaign.id, campaign.name
            FROM ad_group_ad
            WHERE ad_group.id = {ad_group_id} AND ad_group_ad.ad.id = {ad_id} LIMIT 1
        """
        for row in ga.search(customer_id=customer_id, query=query):
            ad = row.ad_group_ad.ad
            result = {
                "id": str(ad.id), "name": ad.name, "type": ad.type_.name,
                "final_urls": list(ad.final_urls), "status": row.ad_group_ad.status.name,
                # ad_group_id is already a function argument (used in the WHERE
                # clause above) — free to thread through. campaign_id/name and
                # account_id come from the SELECT additions above.
                "ad_group_id": str(ad_group_id),
                "campaign_id": str(row.campaign.id), "campaign_name": row.campaign.name,
                "account_id": str(row.customer.id),
            }
            if ad.type_.name == "RESPONSIVE_SEARCH_AD":
                result["headlines"] = [h.text for h in ad.responsive_search_ad.headlines]
                result["descriptions"] = [d.text for d in ad.responsive_search_ad.descriptions]
            return result
        return {"error": f"Ad {ad_id} not found"}
    except Exception as e:
        logger.error("get_ad error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_create_responsive_search_ad(
    refresh_token: str, customer_id: str, ad_group_id: str,
    headlines: list, descriptions: list, final_url: str,
    login_customer_id: str = None,
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        svc = client.get_service("AdGroupAdService")
        ga = client.get_service("GoogleAdsService")
        op = client.get_type("AdGroupAdOperation")
        op.create.ad_group = ga.ad_group_path(customer_id, ad_group_id)
        op.create.status = client.enums.AdGroupAdStatusEnum.PAUSED
        op.create.ad.final_urls.append(final_url)
        for text in headlines:
            h = client.get_type("AdTextAsset")
            h.text = text
            op.create.ad.responsive_search_ad.headlines.append(h)
        for text in descriptions:
            d = client.get_type("AdTextAsset")
            d.text = text
            op.create.ad.responsive_search_ad.descriptions.append(d)
        rn = svc.mutate_ad_group_ads(customer_id=customer_id, operations=[op]).results[0].resource_name
        return {"success": True, "resource_name": rn}
    except Exception as e:
        logger.error("create_responsive_search_ad error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_create_responsive_display_ad(
    refresh_token: str, customer_id: str, ad_group_id: str,
    headlines: list, long_headline: str, descriptions: list,
    business_name: str, final_url: str,
    marketing_image_resource_names: list,
    logo_image_resource_names: list = None,
    square_image_resource_names: list = None,
    square_logo_image_resource_names: list = None,
    login_customer_id: str = None,
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        svc = client.get_service("AdGroupAdService")
        ga = client.get_service("GoogleAdsService")
        op = client.get_type("AdGroupAdOperation")
        op.create.ad_group = ga.ad_group_path(customer_id, ad_group_id)
        op.create.status = client.enums.AdGroupAdStatusEnum.PAUSED
        ad = op.create.ad
        ad.final_urls.append(final_url)
        rda = ad.responsive_display_ad
        rda.business_name = business_name
        rda.long_headline.text = long_headline
        for text in headlines:
            h = client.get_type("AdTextAsset")
            h.text = text
            rda.headlines.append(h)
        for text in descriptions:
            d = client.get_type("AdTextAsset")
            d.text = text
            rda.descriptions.append(d)
        for rn in marketing_image_resource_names:
            img = client.get_type("AdImageAsset")
            img.asset = rn
            rda.marketing_images.append(img)
        for rn in (logo_image_resource_names or []):
            img = client.get_type("AdImageAsset")
            img.asset = rn
            rda.logo_images.append(img)
        for rn in (square_image_resource_names or []):
            img = client.get_type("AdImageAsset")
            img.asset = rn
            rda.square_marketing_images.append(img)
        for rn in (square_logo_image_resource_names or []):
            img = client.get_type("AdImageAsset")
            img.asset = rn
            rda.square_logo_images.append(img)
        result_rn = svc.mutate_ad_group_ads(customer_id=customer_id, operations=[op]).results[0].resource_name
        return {"success": True, "resource_name": result_rn}
    except Exception as e:
        logger.error("create_responsive_display_ad error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_create_demand_gen_multi_asset_ad(
    refresh_token: str, customer_id: str, ad_group_id: str,
    business_name: str, final_url: str,
    headlines: list, descriptions: list,
    marketing_image_resource_names: list,
    square_image_resource_names: list,
    logo_image_resource_names: list,
    youtube_video_resource_names: list = None,
    call_to_action: str = None,
    login_customer_id: str = None,
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        svc = client.get_service("AdGroupAdService")
        ga = client.get_service("GoogleAdsService")
        op = client.get_type("AdGroupAdOperation")
        op.create.ad_group = ga.ad_group_path(customer_id, ad_group_id)
        op.create.status = client.enums.AdGroupAdStatusEnum.PAUSED
        ad = op.create.ad
        ad.name = f"{business_name} Multi-Asset Ad"
        ad.final_urls.append(final_url)
        dg = ad.demand_gen_multi_asset_ad
        dg.business_name = business_name
        for text in headlines:
            h = client.get_type("AdTextAsset")
            h.text = text
            dg.headlines.append(h)
        for text in descriptions:
            d = client.get_type("AdTextAsset")
            d.text = text
            dg.descriptions.append(d)
        for rn in marketing_image_resource_names:
            img = client.get_type("AdImageAsset")
            img.asset = rn
            dg.marketing_images.append(img)
        for rn in square_image_resource_names:
            img = client.get_type("AdImageAsset")
            img.asset = rn
            dg.square_marketing_images.append(img)
        for rn in logo_image_resource_names:
            img = client.get_type("AdImageAsset")
            img.asset = rn
            dg.logo_images.append(img)
        if youtube_video_resource_names:
            for rn in youtube_video_resource_names:
                vid = client.get_type("AdVideoAsset")
                vid.asset = rn
                dg.youtube_videos.append(vid)
        if call_to_action and str(call_to_action).strip():
            _cta_key = call_to_action.strip().upper().replace(" ", "_")
            _cta_value = _CTA_MAP.get(_cta_key)
            if not _cta_value:
                _cta_lower = call_to_action.strip().lower()
                _cta_value = next(
                    (v for v in _CTA_MAP.values() if v.lower() == _cta_lower),
                    None,
                )
            if not _cta_value:
                return {
                    "error": (
                        f"Invalid call_to_action '{call_to_action}'. "
                        f"Valid values: {sorted(_CTA_MAP.values())}"
                    )
                }
            dg.call_to_action_text = _cta_value
        rn = svc.mutate_ad_group_ads(customer_id=customer_id, operations=[op]).results[0].resource_name
        return {"success": True, "resource_name": rn}
    except Exception as e:
        logger.error("create_demand_gen_multi_asset_ad error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_create_demand_gen_carousel_ad(
    refresh_token: str, customer_id: str, ad_group_id: str,
    business_name: str,
    headline: str,
    description: str,
    final_url: str,
    logo_image_resource_name: str,
    carousel_cards: list,
    call_to_action: str = None,
    login_customer_id: str = None,
) -> dict:
    """carousel_cards: list of {headline, marketing_image_rn, square_image_rn,
    final_url(optional), call_to_action(optional)}.

    CTA is PER-CARD (matching Manager — no ad-wide carousel CTA control). The
    ad-level `call_to_action` arg, if given, is only a default for cards that
    don't set their own. Omitted everywhere == Manager's Automated (no CTA)."""
    try:
        def _resolve_carousel_cta(label):
            """CTA label/enum-key -> canonical sentence-case, or None if blank.

            Raises ValueError on an unsupported value."""
            if not label or not str(label).strip():
                return None
            key = str(label).strip().upper().replace(" ", "_")
            val = _CAROUSEL_CTA_MAP.get(key)
            if not val:
                low = str(label).strip().lower()
                val = next(
                    (v for v in _CAROUSEL_CTA_MAP.values() if v.lower() == low), None
                )
            if not val:
                raise ValueError(
                    f"Invalid call_to_action '{label}'. "
                    f"Valid values: {sorted(_CAROUSEL_CTA_MAP.values())}"
                )
            return val

        # Ad-level CTA is a per-card DEFAULT only (Manager has no ad-wide control).
        ad_level_cta = _resolve_carousel_cta(call_to_action)

        client = _build_client(refresh_token, customer_id, login_customer_id)
        ga_svc = client.get_service("GoogleAdsService")
        ops = []
        card_asset_rns = []

        # Phase 1 — create a DemandGenCarouselCardAsset for each card.
        # The Asset resource itself requires final_urls (the parent asset layer,
        # separate from DemandGenCarouselCardAsset sub-fields).
        # Each card can use its own final_url or fall back to the ad-level one.
        for i, card in enumerate(carousel_cards):
            tmp_rn = f"customers/{customer_id}/assets/{-(i + 1)}"
            card_asset_rns.append(tmp_rn)
            op = client.get_type("MutateOperation")
            a = op.asset_operation.create
            a.resource_name = tmp_rn
            a.final_urls.append(card.get("final_url") or final_url)
            cc = a.demand_gen_carousel_card_asset
            cc.headline = card["headline"]
            cc.marketing_image_asset = card["marketing_image_rn"]
            cc.square_marketing_image_asset = card["square_image_rn"]
            # Per-card CTA (card's own, else the ad-level default). Omit = Automated.
            card_cta = _resolve_carousel_cta(card.get("call_to_action")) or ad_level_cta
            if card_cta:
                cc.call_to_action_text = card_cta
            ops.append(op)

        # Phase 2 — create the ad referencing those card asset resource names.
        # No ad-level call_to_action_text — carousel CTA is per-card (Manager parity).
        op = client.get_type("MutateOperation")
        aga = op.ad_group_ad_operation.create
        aga.ad_group = ga_svc.ad_group_path(customer_id, ad_group_id)
        aga.status = client.enums.AdGroupAdStatusEnum.PAUSED
        ad = aga.ad
        ad.name = f"{business_name} Carousel Ad"
        ad.final_urls.append(final_url)
        dg = ad.demand_gen_carousel_ad
        dg.business_name = business_name
        dg._pb.headline.text = headline
        dg._pb.description.text = description
        dg._pb.logo_image.asset = logo_image_resource_name
        for tmp_rn in card_asset_rns:
            dg._pb.carousel_cards.add().asset = tmp_rn
        ops.append(op)

        response = ga_svc.mutate(customer_id=customer_id, mutate_operations=ops)
        ad_rn = None
        for result in response.mutate_operation_responses:
            r = getattr(result, "ad_group_ad_result", None)
            if r and r.resource_name:
                ad_rn = r.resource_name
                break
        return {"success": True, "resource_name": ad_rn}
    except ValueError as ve:
        return {"error": str(ve)}
    except Exception as e:
        logger.error("create_demand_gen_carousel_ad error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_create_demand_gen_video_responsive_ad(
    refresh_token: str, customer_id: str, ad_group_id: str,
    business_name: str, final_url: str,
    headlines: list, long_headlines: list, descriptions: list,
    youtube_video_resource_names: list,
    logo_image_resource_names: list,
    breadcrumb1: str = None, breadcrumb2: str = None,
    ad_name: str = None,
    call_to_action: str = None,
    login_customer_id: str = None,
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        svc = client.get_service("AdGroupAdService")
        ga = client.get_service("GoogleAdsService")
        op = client.get_type("AdGroupAdOperation")
        op.create.ad_group = ga.ad_group_path(customer_id, ad_group_id)
        op.create.status = client.enums.AdGroupAdStatusEnum.PAUSED
        ad = op.create.ad
        ad.name = ad_name or f"{business_name} Video Responsive Ad"
        ad.final_urls.append(final_url)
        dg = ad.demand_gen_video_responsive_ad
        dg._pb.business_name.text = business_name
        if breadcrumb1:
            dg._pb.breadcrumb1 = breadcrumb1
        if breadcrumb2:
            dg._pb.breadcrumb2 = breadcrumb2
        for text in headlines:
            dg._pb.headlines.add().text = text
        for text in long_headlines:
            dg._pb.long_headlines.add().text = text
        for text in descriptions:
            dg._pb.descriptions.add().text = text
        for rn in youtube_video_resource_names:
            dg._pb.videos.add().asset = rn
        for rn in logo_image_resource_names:
            dg._pb.logo_images.add().asset = rn

        # Optional CTA. Unlike Image/Carousel (plain-string call_to_action_text),
        # Video's CTA is a CallToActionAsset REFERENCE (an enum). Resolve the
        # label/enum-key -> CallToActionTypeEnum, then create the asset and link
        # it into demand_gen_video_responsive_ad.call_to_actions in ONE atomic
        # mutate (temp resource name). Omitted == Manager's Automated default —
        # in which case we keep the original single-op path untouched.
        if call_to_action and str(call_to_action).strip():
            cta_key = str(call_to_action).strip().upper().replace(" ", "_")
            try:
                cta_enum = client.enums.CallToActionTypeEnum[cta_key]
            except KeyError:
                valid = sorted(
                    e.name for e in client.enums.CallToActionTypeEnum
                    if e.name not in ("UNSPECIFIED", "UNKNOWN")
                )
                return {
                    "error": (
                        f"Invalid call_to_action '{call_to_action}'. "
                        f"Valid values: {valid}"
                    )
                }
            tmp_asset_rn = f"customers/{customer_id}/assets/-1"
            dg._pb.call_to_actions.add().asset = tmp_asset_rn
            asset_mo = client.get_type("MutateOperation")
            asset_mo._pb.asset_operation.create.resource_name = tmp_asset_rn
            asset_mo._pb.asset_operation.create.call_to_action_asset.call_to_action = cta_enum.value
            ad_mo = client.get_type("MutateOperation")
            ad_mo._pb.ad_group_ad_operation.CopyFrom(op._pb)
            resp = ga.mutate(
                customer_id=customer_id, mutate_operations=[asset_mo, ad_mo],
            )
            ad_rn = None
            for r in resp.mutate_operation_responses:
                if r._pb.HasField("ad_group_ad_result"):
                    ad_rn = r.ad_group_ad_result.resource_name
            return {"success": True, "resource_name": ad_rn}

        rn = svc.mutate_ad_group_ads(customer_id=customer_id, operations=[op]).results[0].resource_name
        return {"success": True, "resource_name": rn}
    except Exception as e:
        logger.error("create_demand_gen_video_responsive_ad error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_update_ad(
    refresh_token: str, customer_id: str, ad_group_id: str, ad_id: str,
    ad_type: str = "rsa",
    headlines: list = None, descriptions: list = None, final_url: str = None,
    phone_number: str = None,
    marketing_image_resource_names: list = None,
    logo_image_resource_names: list = None,
    login_customer_id: str = None,
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        svc = client.get_service("AdGroupAdService")
        ga = client.get_service("GoogleAdsService")
        op = client.get_type("AdGroupAdOperation")
        op.update.resource_name = ga.ad_group_ad_path(customer_id, ad_group_id, ad_id)
        fields = []

        if ad_type == "rsa":
            # RSA asset fields are immutable — Google requires REMOVE + CREATE.
            # Fetch current content, merge with new values, remove old ad, create new.
            query = (
                "SELECT "
                "ad_group_ad.ad.responsive_search_ad.headlines, "
                "ad_group_ad.ad.responsive_search_ad.descriptions, "
                "ad_group_ad.ad.final_urls, "
                "ad_group_ad.status "
                "FROM ad_group_ad "
                f"WHERE ad_group_ad.ad.id = {ad_id}"
            )
            rows = list(ga.search(customer_id=customer_id, query=query))
            if not rows:
                return {"error": f"Ad {ad_id} not found"}
            current = rows[0].ad_group_ad
            cur_headlines  = [h.text for h in current.ad.responsive_search_ad.headlines]
            cur_descriptions = [d.text for d in current.ad.responsive_search_ad.descriptions]
            cur_final_urls = list(current.ad.final_urls)
            cur_status = current.status
            new_headlines    = headlines     if headlines     is not None else cur_headlines
            new_descriptions = descriptions  if descriptions  is not None else cur_descriptions
            new_final_urls   = [final_url]   if final_url     is not None else cur_final_urls
            # Remove old ad
            remove_op = client.get_type("AdGroupAdOperation")
            remove_op.remove = ga.ad_group_ad_path(customer_id, ad_group_id, ad_id)
            # Create replacement RSA
            create_op = client.get_type("AdGroupAdOperation")
            create_op.create.ad_group = ga.ad_group_path(customer_id, ad_group_id)
            create_op.create.status = cur_status
            for text in new_headlines:
                h = client.get_type("AdTextAsset")
                h.text = text
                create_op.create.ad.responsive_search_ad.headlines.append(h)
            for text in new_descriptions:
                d = client.get_type("AdTextAsset")
                d.text = text
                create_op.create.ad.responsive_search_ad.descriptions.append(d)
            for url in new_final_urls:
                create_op.create.ad.final_urls.append(url)
            response = svc.mutate_ad_group_ads(
                customer_id=customer_id,
                operations=[remove_op, create_op],
            )
            new_rn = response.results[1].resource_name if len(response.results) > 1 else ""
            new_ad_id = new_rn.split("~")[-1] if new_rn else None
            return {
                "success": True,
                "old_ad_id": ad_id,
                "new_ad_id": new_ad_id,
                "note": "RSA recreated with updated content (remove+create)",
            }

        elif ad_type == "call_ad":
            if headlines is not None:
                for text in headlines:
                    h = client.get_type("AdTextAsset")
                    h.text = text
                    op.update.ad.call_ad.headlines.append(h)
                fields.append("ad.call_ad.headlines")
            if descriptions is not None:
                for text in descriptions:
                    d = client.get_type("AdTextAsset")
                    d.text = text
                    op.update.ad.call_ad.descriptions.append(d)
                fields.append("ad.call_ad.descriptions")
            if phone_number is not None:
                op.update.ad.call_ad.phone_number = phone_number
                fields.append("ad.call_ad.phone_number")

        elif ad_type == "responsive_display":
            if headlines is not None:
                for text in headlines:
                    h = client.get_type("AdTextAsset")
                    h.text = text
                    op.update.ad.responsive_display_ad.headlines.append(h)
                fields.append("ad.responsive_display_ad.headlines")
            if descriptions is not None:
                for text in descriptions:
                    d = client.get_type("AdTextAsset")
                    d.text = text
                    op.update.ad.responsive_display_ad.descriptions.append(d)
                fields.append("ad.responsive_display_ad.descriptions")
            if marketing_image_resource_names is not None:
                for rn in marketing_image_resource_names:
                    img = client.get_type("AdImageAsset")
                    img.asset = rn
                    op.update.ad.responsive_display_ad.marketing_images.append(img)
                fields.append("ad.responsive_display_ad.marketing_images")
            if logo_image_resource_names is not None:
                for rn in logo_image_resource_names:
                    img = client.get_type("AdImageAsset")
                    img.asset = rn
                    op.update.ad.responsive_display_ad.logo_images.append(img)
                fields.append("ad.responsive_display_ad.logo_images")

        else:
            return {"error": f"Unsupported ad_type '{ad_type}'. Use: rsa, call_ad, responsive_display"}

        if final_url is not None:
            op.update.ad.final_urls.append(final_url)
            fields.append("ad.final_urls")

        if not fields:
            return {"error": "No fields to update"}
        op.update_mask.CopyFrom(_mask(*fields))
        svc.mutate_ad_group_ads(customer_id=customer_id, operations=[op])
        return {"success": True, "ad_id": ad_id}
    except Exception as e:
        logger.error("update_ad error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_update_ad_status(
    refresh_token: str, customer_id: str, ad_group_id: str, ad_id: str, status: str,
    login_customer_id: str = None,
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        svc = client.get_service("AdGroupAdService")
        ga = client.get_service("GoogleAdsService")
        op = client.get_type("AdGroupAdOperation")
        op.update.resource_name = ga.ad_group_ad_path(customer_id, ad_group_id, ad_id)
        op.update.status = client.enums.AdGroupAdStatusEnum[status]
        op.update_mask.CopyFrom(_mask("status"))
        svc.mutate_ad_group_ads(customer_id=customer_id, operations=[op])
        return {"success": True, "ad_id": ad_id, "status": status}
    except Exception as e:
        logger.error("update_ad_status error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_remove_ad(refresh_token: str, customer_id: str, ad_group_id: str, ad_id: str, login_customer_id: str = None) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        svc = client.get_service("AdGroupAdService")
        ga = client.get_service("GoogleAdsService")
        op = client.get_type("AdGroupAdOperation")
        op.remove = ga.ad_group_ad_path(customer_id, ad_group_id, ad_id)
        svc.mutate_ad_group_ads(customer_id=customer_id, operations=[op])
        return {"success": True, "ad_id": ad_id}
    except Exception as e:
        logger.error("remove_ad error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_list_assets(refresh_token: str, customer_id: str, asset_type: str = None, login_customer_id: str = None) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        ga = client.get_service("GoogleAdsService")
        where = f"WHERE asset.type = '{asset_type}'" if asset_type else ""
        query = f"SELECT asset.id, asset.name, asset.type FROM asset {where}"
        assets = [
            {"id": str(row.asset.id), "name": row.asset.name, "type": row.asset.type_.name}
            for row in ga.search(customer_id=customer_id, query=query)
        ]
        return {"assets": assets}
    except Exception as e:
        logger.error("list_assets error: %s", e)
        return {"error": _friendly_ga_error(e)}


# ================================================================
# KEYWORDS & TARGETING
# ================================================================

def _sync_list_keywords(refresh_token: str, customer_id: str, ad_group_id: str = None, login_customer_id: str = None) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        ga = client.get_service("GoogleAdsService")
        ag_filter = f"AND ad_group.id = {ad_group_id}" if ad_group_id else ""
        query = f"""
            SELECT
              ad_group_criterion.criterion_id, ad_group_criterion.keyword.text,
              ad_group_criterion.keyword.match_type, ad_group_criterion.status,
              ad_group_criterion.cpc_bid_micros, ad_group.id, ad_group.name,
              campaign.id, campaign.name
            FROM ad_group_criterion
            WHERE ad_group_criterion.type = 'KEYWORD'
              AND ad_group_criterion.status != 'REMOVED'
              {ag_filter}
        """
        keywords = [
            {
                "criterion_id": str(row.ad_group_criterion.criterion_id),
                "text": row.ad_group_criterion.keyword.text,
                "match_type": row.ad_group_criterion.keyword.match_type.name,
                "status": row.ad_group_criterion.status.name,
                "cpc_bid_usd": round(row.ad_group_criterion.cpc_bid_micros / 1_000_000, 4) if row.ad_group_criterion.cpc_bid_micros else None,
                "ad_group_id": str(row.ad_group.id), "ad_group_name": row.ad_group.name,
                # campaign.id/name joined from the same ad_group_criterion resource
                # (same join pattern already proven on _sync_list_ads); account_id
                # is a free stamp since customer_id is already a function arg.
                "campaign_id": str(row.campaign.id), "campaign_name": row.campaign.name,
                "account_id": str(customer_id),
            }
            for row in ga.search(customer_id=customer_id, query=query)
        ]
        return {"keywords": keywords}
    except Exception as e:
        logger.error("list_keywords error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_add_keywords(
    refresh_token: str, customer_id: str, ad_group_id: str,
    keywords: list, match_type: str = "BROAD",
    cpc_bid_micros: int = None, status: str = "ENABLED",
    login_customer_id: str = None,
) -> dict:
    """keywords: list of str or dict{text, match_type?, cpc_bid_micros?, status?}"""
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        svc = client.get_service("AdGroupCriterionService")
        ga = client.get_service("GoogleAdsService")
        ad_group_rn = ga.ad_group_path(customer_id, ad_group_id)
        ops = []
        for kw in keywords:
            if isinstance(kw, str):
                text, kw_match, kw_bid, kw_status = kw, match_type, cpc_bid_micros, status
            else:
                text = kw.get("text") or kw.get("keyword_text", "")
                kw_match = kw.get("match_type", match_type)
                kw_bid = kw.get("cpc_bid_micros", cpc_bid_micros)
                kw_status = kw.get("status", status)
            if not text:
                continue
            op = client.get_type("AdGroupCriterionOperation")
            op.create.ad_group = ad_group_rn
            op.create.status = client.enums.AdGroupCriterionStatusEnum[kw_status]
            op.create.keyword.text = text
            op.create.keyword.match_type = client.enums.KeywordMatchTypeEnum[kw_match]
            if kw_bid:
                op.create.cpc_bid_micros = kw_bid
            ops.append(op)
        if not ops:
            return {"error": "No valid keywords provided"}
        results = svc.mutate_ad_group_criteria(customer_id=customer_id, operations=ops).results
        return {
            "success": True,
            "added": len(results),
            "resource_names": [r.resource_name for r in results],
        }
    except Exception as e:
        logger.error("add_keywords error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_update_keyword_status(
    refresh_token: str, customer_id: str, ad_group_id: str, criterion_id: str, status: str,
    login_customer_id: str = None,
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        svc = client.get_service("AdGroupCriterionService")
        ga = client.get_service("GoogleAdsService")
        op = client.get_type("AdGroupCriterionOperation")
        op.update.resource_name = ga.ad_group_criterion_path(customer_id, ad_group_id, criterion_id)
        op.update.status = client.enums.AdGroupCriterionStatusEnum[status]
        op.update_mask.CopyFrom(_mask("status"))
        svc.mutate_ad_group_criteria(customer_id=customer_id, operations=[op])
        return {"success": True, "criterion_id": criterion_id, "status": status}
    except Exception as e:
        logger.error("update_keyword_status error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_remove_keyword(
    refresh_token: str, customer_id: str, ad_group_id: str, criterion_id: str,
    login_customer_id: str = None,
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        svc = client.get_service("AdGroupCriterionService")
        ga = client.get_service("GoogleAdsService")
        op = client.get_type("AdGroupCriterionOperation")
        op.remove = ga.ad_group_criterion_path(customer_id, ad_group_id, criterion_id)
        svc.mutate_ad_group_criteria(customer_id=customer_id, operations=[op])
        return {"success": True, "criterion_id": criterion_id}
    except Exception as e:
        logger.error("remove_keyword error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_set_keyword_bid(
    refresh_token: str, customer_id: str, ad_group_id: str,
    criterion_id: str, cpc_bid_micros: int,
    login_customer_id: str = None,
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        svc = client.get_service("AdGroupCriterionService")
        ga = client.get_service("GoogleAdsService")
        op = client.get_type("AdGroupCriterionOperation")
        op.update.resource_name = ga.ad_group_criterion_path(customer_id, ad_group_id, criterion_id)
        op.update.cpc_bid_micros = cpc_bid_micros
        op.update_mask.CopyFrom(_mask("cpc_bid_micros"))
        svc.mutate_ad_group_criteria(customer_id=customer_id, operations=[op])
        return {"success": True, "criterion_id": criterion_id, "cpc_bid_micros": cpc_bid_micros}
    except Exception as e:
        logger.error("set_keyword_bid error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_set_ad_group_bid(
    refresh_token: str, customer_id: str, ad_group_id: str, cpc_bid_micros: int,
    login_customer_id: str = None,
) -> dict:
    return _sync_update_ad_group(refresh_token, customer_id, ad_group_id, cpc_bid_micros=cpc_bid_micros, login_customer_id=login_customer_id)


def _sync_list_negative_keywords(
    refresh_token: str, customer_id: str,
    campaign_id: str = None, ad_group_id: str = None,
    login_customer_id: str = None,
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        ga = client.get_service("GoogleAdsService")
        neg_keywords = []

        if campaign_id or not ad_group_id:
            camp_filter = f"AND campaign.id = {campaign_id}" if campaign_id else ""
            query = f"""
                SELECT
                  campaign_criterion.criterion_id, campaign_criterion.keyword.text,
                  campaign_criterion.keyword.match_type, campaign.id, campaign.name
                FROM campaign_criterion
                WHERE campaign_criterion.type = 'KEYWORD'
                  AND campaign_criterion.negative = true
                  {camp_filter}
            """
            for row in ga.search(customer_id=customer_id, query=query):
                neg_keywords.append({
                    "level": "campaign",
                    "criterion_id": str(row.campaign_criterion.criterion_id),
                    "text": row.campaign_criterion.keyword.text,
                    "match_type": row.campaign_criterion.keyword.match_type.name,
                    "campaign_id": str(row.campaign.id),
                    "account_id": str(customer_id),
                })

        if ad_group_id:
            query = f"""
                SELECT
                  ad_group_criterion.criterion_id, ad_group_criterion.keyword.text,
                  ad_group_criterion.keyword.match_type, ad_group.id,
                  campaign.id, campaign.name
                FROM ad_group_criterion
                WHERE ad_group.id = {ad_group_id}
                  AND ad_group_criterion.type = 'KEYWORD'
                  AND ad_group_criterion.negative = true
            """
            for row in ga.search(customer_id=customer_id, query=query):
                neg_keywords.append({
                    "level": "ad_group",
                    "criterion_id": str(row.ad_group_criterion.criterion_id),
                    "text": row.ad_group_criterion.keyword.text,
                    "match_type": row.ad_group_criterion.keyword.match_type.name,
                    "ad_group_id": str(row.ad_group.id),
                    # campaign.id/name joined the same way as the campaign-level
                    # branch above (which already carries campaign_id) — this
                    # ad_group-scoped branch was previously missing it.
                    "campaign_id": str(row.campaign.id), "campaign_name": row.campaign.name,
                    "account_id": str(customer_id),
                })
        return {"negative_keywords": neg_keywords}
    except Exception as e:
        logger.error("list_negative_keywords error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_add_negative_keyword(
    refresh_token: str, customer_id: str, keyword_text: str,
    match_type: str = "BROAD", campaign_id: str = None, ad_group_id: str = None,
    login_customer_id: str = None,
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        ga = client.get_service("GoogleAdsService")
        if campaign_id:
            svc = client.get_service("CampaignCriterionService")
            op = client.get_type("CampaignCriterionOperation")
            op.create.campaign = ga.campaign_path(customer_id, campaign_id)
            op.create.negative = True
            op.create.keyword.text = keyword_text
            op.create.keyword.match_type = client.enums.KeywordMatchTypeEnum[match_type]
            rn = svc.mutate_campaign_criteria(customer_id=customer_id, operations=[op]).results[0].resource_name
            return {"success": True, "level": "campaign", "resource_name": rn}
        elif ad_group_id:
            svc = client.get_service("AdGroupCriterionService")
            op = client.get_type("AdGroupCriterionOperation")
            op.create.ad_group = ga.ad_group_path(customer_id, ad_group_id)
            op.create.negative = True
            op.create.keyword.text = keyword_text
            op.create.keyword.match_type = client.enums.KeywordMatchTypeEnum[match_type]
            rn = svc.mutate_ad_group_criteria(customer_id=customer_id, operations=[op]).results[0].resource_name
            return {"success": True, "level": "ad_group", "resource_name": rn}
        return {"error": "Must provide either campaign_id or ad_group_id"}
    except Exception as e:
        logger.error("add_negative_keyword error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_list_location_targets(refresh_token: str, customer_id: str, campaign_id: str, login_customer_id: str = None) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        ga = client.get_service("GoogleAdsService")
        query = f"""
            SELECT
              campaign_criterion.criterion_id,
              campaign_criterion.location.geo_target_constant,
              campaign_criterion.negative, campaign_criterion.bid_modifier
            FROM campaign_criterion
            WHERE campaign.id = {campaign_id} AND campaign_criterion.type = 'LOCATION'
        """
        locations = [
            {
                # campaign_id: already the function argument used in the WHERE
                # clause above — thread it through rather than adding a GAQL
                # field, since this query is already scoped to one campaign.
                "campaign_id": str(campaign_id),
                "criterion_id": str(row.campaign_criterion.criterion_id),
                "geo_target_constant": row.campaign_criterion.location.geo_target_constant,
                "negative": row.campaign_criterion.negative,
                "bid_modifier": row.campaign_criterion.bid_modifier,
            }
            for row in ga.search(customer_id=customer_id, query=query)
        ]
        return {"location_targets": locations}
    except Exception as e:
        logger.error("list_location_targets error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _resolve_geo_target_id(ga, client, customer_id: str, location: str) -> str:
    """Resolve a location name (e.g. "India", "California", "New York") to a
    numeric geo_target_constant ID. Digit strings pass through unchanged.

    Mirrors _resolve_language_id — no hardcoded name→ID map to drift. Tries
    GeoTargetConstantService.SuggestGeoTargetConstants first (the purpose-built
    lookup; returns canonical, reachable constants ranked by reach), then falls
    back to a geo_target_constant GAQL lookup by title-cased name."""
    loc = str(location).strip()
    if loc.isdigit():
        return loc
    # 1) SuggestGeoTargetConstants — purpose-built name → constant lookup.
    try:
        gtc_service = client.get_service("GeoTargetConstantService")
        req = client.get_type("SuggestGeoTargetConstantsRequest")
        req.locale = "en"
        req.location_names.names.append(loc)
        resp = gtc_service.suggest_geo_target_constants(request=req)
        best = None
        best_reach = -1
        for suggestion in resp.geo_target_constant_suggestions:
            gtc = suggestion.geo_target_constant
            if gtc.status.name not in ("ENABLED", ""):
                continue
            # Prefer the most reachable match for an ambiguous name.
            if suggestion.reach > best_reach:
                best_reach = suggestion.reach
                best = gtc
        if best is not None:
            return str(best.id)
    except Exception as e:  # noqa: BLE001 — fall through to GAQL lookup
        logger.warning("suggest_geo_target_constants failed for %r: %s", loc, e)
    # 2) Fallback: GAQL lookup by exact (title-cased) name.
    normalized = loc.title()
    query = (
        f"SELECT geo_target_constant.id, geo_target_constant.name, "
        f"geo_target_constant.status "
        f"FROM geo_target_constant "
        f"WHERE geo_target_constant.name = '{normalized}' "
        f"AND geo_target_constant.status = 'ENABLED' "
        f"LIMIT 1"
    )
    try:
        for row in ga.search(customer_id=customer_id, query=query):
            return str(row.geo_target_constant.id)
    except Exception as e:  # noqa: BLE001
        logger.warning("geo_target_constant lookup failed for %r: %s", loc, e)
    return None


def _sync_resolve_geo_targets(refresh_token: str, customer_id: str, names: list) -> dict:
    """Resolve a batch of location NAMES to their canonical Google geo targets.

    Used by the agent's name_resolver to canonicalize campaign `locations` for
    display (e.g. "pune" → "Pune,Maharashtra,India") before the confirmation
    card — mirroring how Meta cities are canonicalized. One
    SuggestGeoTargetConstants call for the whole list; suggestions map back to
    their input via `suggestion.search_term`. For each input we keep the
    highest-reach ENABLED match. Unmatched inputs come back with id=None so the
    caller can keep the raw string.

    Returns {"results": [{input, id, name, canonical_name}, ...]}.
    """
    try:
        client = _build_client(refresh_token)
        gtc_service = client.get_service("GeoTargetConstantService")
        wanted = [str(n).strip() for n in (names or []) if str(n).strip()]
        # Seed every input as an unmatched result; fill in as suggestions arrive.
        best: dict = {n.casefold(): {"input": n, "id": None, "name": None, "canonical_name": None}
                      for n in wanted}
        best_reach: dict = {n.casefold(): -1 for n in wanted}
        if wanted:
            req = client.get_type("SuggestGeoTargetConstantsRequest")
            req.locale = "en"
            for n in wanted:
                req.location_names.names.append(n)
            resp = gtc_service.suggest_geo_target_constants(request=req)
            for suggestion in resp.geo_target_constant_suggestions:
                term = (suggestion.search_term or "").casefold()
                if term not in best:
                    continue
                gtc = suggestion.geo_target_constant
                if gtc.status.name not in ("ENABLED", ""):
                    continue
                if suggestion.reach > best_reach[term]:
                    best_reach[term] = suggestion.reach
                    best[term] = {
                        "input": best[term]["input"],
                        "id": str(gtc.id),
                        "name": gtc.name,
                        "canonical_name": gtc.canonical_name,
                    }
        return {"results": [best[n.casefold()] for n in wanted]}
    except Exception as e:  # noqa: BLE001
        logger.warning("resolve_geo_targets failed: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_add_location_targeting(
    refresh_token: str, customer_id: str, campaign_id: str,
    geo_target_constant_id: str, negative: bool = False,
    login_customer_id: str = None,
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        svc = client.get_service("CampaignCriterionService")
        ga = client.get_service("GoogleAdsService")
        # Accept a location NAME or a numeric id. Resolve names → geo target id
        # so callers can pass "India" / "California" instead of "2356" / "21137".
        resolved = _resolve_geo_target_id(ga, client, customer_id, geo_target_constant_id)
        if resolved is None:
            return {
                "error": (
                    f"Couldn't find a Google location matching '{geo_target_constant_id}' — "
                    f"try a country/state/city name (e.g. 'India', 'California') or a numeric "
                    f"geo target id."
                )
            }
        op = client.get_type("CampaignCriterionOperation")
        op.create.campaign = ga.campaign_path(customer_id, campaign_id)
        op.create.location.geo_target_constant = f"geoTargetConstants/{resolved}"
        op.create.negative = negative
        rn = svc.mutate_campaign_criteria(customer_id=customer_id, operations=[op]).results[0].resource_name
        return {"success": True, "resource_name": rn}
    except Exception as e:
        err_str = str(e)
        if "OWNED_AND_OPERATED" in err_str:
            return {
                "error": (
                    "Location targeting via CampaignCriterionService is not supported for "
                    "Demand Gen (or YouTube) campaigns. These campaigns run on Google's owned "
                    "networks where traditional campaign criteria are blocked. "
                    "Set locations at campaign creation time or manage them in the Google Ads UI."
                )
            }
        logger.error("add_location_targeting error: %s", e)
        return {"error": err_str}


def _sync_list_audiences(refresh_token: str, customer_id: str, login_customer_id: str = None) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        ga = client.get_service("GoogleAdsService")
        query = """
            SELECT
              user_list.id, user_list.name, user_list.description,
              user_list.membership_status, user_list.size_for_display,
              user_list.size_for_search
            FROM user_list
        """
        audiences = [
            {
                "id": str(row.user_list.id), "name": row.user_list.name,
                "description": row.user_list.description,
                "membership_status": row.user_list.membership_status.name,
                "size_for_display": row.user_list.size_for_display,
                "size_for_search": row.user_list.size_for_search,
            }
            for row in ga.search(customer_id=customer_id, query=query)
        ]
        return {"audiences": audiences}
    except Exception as e:
        logger.error("list_audiences error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _get_ad_group_channel_type(ga, customer_id: str, ad_group_id: str) -> str:
    """Return the advertising_channel_type name of the campaign containing this ad group."""
    query = (
        f"SELECT campaign.advertising_channel_type "
        f"FROM ad_group WHERE ad_group.id = {ad_group_id} LIMIT 1"
    )
    for row in ga.search(customer_id=customer_id, query=query):
        return row.campaign.advertising_channel_type.name
    return None


_DEMAND_GEN_CRITERION_ERROR = (
    "This targeting criterion is not supported for Demand Gen ad groups via "
    "AdGroupCriterionService. For audience targeting on Demand Gen, use "
    "google_ads_create_customer_audience to create a Customer Audience with the "
    "desired demographic dimensions, then attach it with "
    "google_ads_attach_audience_to_demand_gen_ad_group."
)


def _sync_add_audience_targeting(
    refresh_token: str, customer_id: str, ad_group_id: str, user_list_id: str,
    login_customer_id: str = None,
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        svc = client.get_service("AdGroupCriterionService")
        ga = client.get_service("GoogleAdsService")
        if _get_ad_group_channel_type(ga, customer_id, ad_group_id) == "DEMAND_GEN":
            return {"error": _DEMAND_GEN_CRITERION_ERROR}
        op = client.get_type("AdGroupCriterionOperation")
        op.create.ad_group = ga.ad_group_path(customer_id, ad_group_id)
        op.create.user_list.user_list = ga.user_list_path(customer_id, user_list_id)
        rn = svc.mutate_ad_group_criteria(customer_id=customer_id, operations=[op]).results[0].resource_name
        return {"success": True, "resource_name": rn}
    except Exception as e:
        logger.error("add_audience_targeting error: %s", e)
        return {"error": _friendly_ga_error(e)}


# Gap A ─ Language targeting


def _resolve_language_id(ga, customer_id: str, lang: str) -> str:
    """Resolve a language name or numeric string to a language_constant ID.
    Queries the Google Ads API so there is no hardcoded name→ID map to drift."""
    lang = str(lang).strip()
    if lang.isdigit():
        return lang
    # GAQL does not support LOWER() — normalize input to title case to match API values
    # e.g. "english" → "English", "HINDI" → "Hindi", "chinese (simplified)" → "Chinese (Simplified)"
    normalized = lang.title()
    query = (
        f"SELECT language_constant.id, language_constant.name "
        f"FROM language_constant "
        f"WHERE language_constant.targetable = TRUE "
        f"AND language_constant.name = '{normalized}' "
        f"LIMIT 1"
    )
    for row in ga.search(customer_id=customer_id, query=query):
        return str(row.language_constant.id)
    return None


def _sync_resolve_languages(refresh_token: str, customer_id: str, names: list, login_customer_id: str = None) -> dict:
    """Resolve a batch of language NAMES to language constants, for
    display/confirmation and pre-create validation (not a mutation).

    Fetches the targetable language list once, exact-matches each input
    (case-insensitive), and on a miss returns a `suggestion` — the closest
    valid language name via difflib — so the agent can say "did you mean
    English?" and re-ask BEFORE creating the campaign (instead of a buried
    post-create warning). Numeric inputs pass through.

    Returns {"results": [{input, id, name, suggestion}, ...]} — one per input,
    in order. id=None means unresolved (keep the raw string + surface the
    suggestion).
    """
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        ga = client.get_service("GoogleAdsService")
        rows = list(ga.search(
            customer_id=customer_id,
            query=("SELECT language_constant.id, language_constant.name "
                   "FROM language_constant WHERE language_constant.targetable = TRUE"),
        ))
        # name (casefolded) -> (id, canonical name)
        by_name = {r.language_constant.name.casefold(): (str(r.language_constant.id), r.language_constant.name)
                   for r in rows}
        all_names = [r.language_constant.name for r in rows]

        results = []
        for raw in (names or []):
            val = str(raw).strip()
            if not val:
                continue
            if val.isdigit():
                results.append({"input": val, "id": val, "name": val, "suggestion": None})
                continue
            hit = by_name.get(val.casefold())
            if hit:
                results.append({"input": val, "id": hit[0], "name": hit[1], "suggestion": None})
                continue
            # Miss — closest valid language name as a "did you mean" hint.
            close = difflib.get_close_matches(val.title(), all_names, n=1, cutoff=0.6)
            results.append({"input": val, "id": None, "name": None,
                            "suggestion": close[0] if close else None})
        return {"results": results}
    except Exception as e:  # noqa: BLE001
        logger.warning("resolve_languages failed: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_list_language_constants(refresh_token: str, customer_id: str, login_customer_id: str = None) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        ga = client.get_service("GoogleAdsService")
        query = (
            "SELECT language_constant.id, language_constant.name, language_constant.code "
            "FROM language_constant "
            "WHERE language_constant.targetable = TRUE "
            "ORDER BY language_constant.name"
        )
        languages = [
            {"id": str(row.language_constant.id),
             "name": row.language_constant.name,
             "code": row.language_constant.code}
            for row in ga.search(customer_id=customer_id, query=query)
        ]
        return {"languages": languages}
    except Exception as e:
        logger.error("list_language_constants error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_add_language_targeting(
    refresh_token: str, customer_id: str, campaign_id: str, language_ids: list,
    login_customer_id: str = None,
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        svc = client.get_service("CampaignCriterionService")
        ga = client.get_service("GoogleAdsService")
        ops = []
        unresolved = []
        for lang in language_ids:
            resolved = _resolve_language_id(ga, customer_id, lang)
            if resolved is None:
                unresolved.append(lang)
                continue
            op = client.get_type("CampaignCriterionOperation")
            op.create.campaign = ga.campaign_path(customer_id, campaign_id)
            op.create.language.language_constant = f"languageConstants/{resolved}"
            ops.append(op)
        if unresolved:
            return {"error": f"Could not resolve language(s): {unresolved}. Use google_ads_list_language_constants to find the exact name or pass numeric IDs directly."}
        if not ops:
            return {"error": "No valid language IDs to add"}
        results = svc.mutate_campaign_criteria(customer_id=customer_id, operations=ops).results
        return {"success": True, "resource_names": [r.resource_name for r in results]}
    except Exception as e:
        err_str = str(e)
        if "OWNED_AND_OPERATED" in err_str:
            return {
                "error": (
                    "Language targeting via CampaignCriterionService is not supported for "
                    "Demand Gen (or YouTube) campaigns. These campaigns run on Google's owned "
                    "networks where traditional campaign criteria are blocked. "
                    "Set languages at campaign creation time or manage them in the Google Ads UI."
                )
            }
        logger.error("add_language_targeting error: %s", e)
        return {"error": err_str}


# Gap B ─ Gender targeting (ad group level)
def _sync_add_gender_targeting(
    refresh_token: str, customer_id: str, ad_group_id: str,
    genders: list, negative: bool = False, bid_modifier: float = None,
    login_customer_id: str = None,
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        svc = client.get_service("AdGroupCriterionService")
        ga = client.get_service("GoogleAdsService")
        if _get_ad_group_channel_type(ga, customer_id, ad_group_id) == "DEMAND_GEN":
            return {"error": _DEMAND_GEN_CRITERION_ERROR}
        ops = []
        for gender in genders:
            # Normalize: Google's proto field is named UNDETERMINED_GENDER internally,
            # but the GenderTypeEnum value is UNDETERMINED. Accept either form.
            g = gender.upper().replace("_GENDER", "")
            op = client.get_type("AdGroupCriterionOperation")
            crit = op.create
            crit.ad_group = ga.ad_group_path(customer_id, ad_group_id)
            crit.negative = negative
            crit.gender.type_ = client.enums.GenderTypeEnum[g]
            if bid_modifier is not None:
                crit.bid_modifier = bid_modifier
            ops.append(op)
        results = svc.mutate_ad_group_criteria(customer_id=customer_id, operations=ops).results
        return {"success": True, "resource_names": [r.resource_name for r in results]}
    except Exception as e:
        logger.error("add_gender_targeting error: %s", e)
        return {"error": _friendly_ga_error(e)}


# Gap B ─ Age-range targeting (ad group level)
def _sync_add_age_range_targeting(
    refresh_token: str, customer_id: str, ad_group_id: str,
    age_ranges: list, negative: bool = False, bid_modifier: float = None,
    login_customer_id: str = None,
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        svc = client.get_service("AdGroupCriterionService")
        ga = client.get_service("GoogleAdsService")
        if _get_ad_group_channel_type(ga, customer_id, ad_group_id) == "DEMAND_GEN":
            return {"error": _DEMAND_GEN_CRITERION_ERROR}
        ops = []
        for age_range in age_ranges:
            op = client.get_type("AdGroupCriterionOperation")
            crit = op.create
            crit.ad_group = ga.ad_group_path(customer_id, ad_group_id)
            crit.negative = negative
            crit.age_range.type_ = client.enums.AgeRangeTypeEnum[age_range.upper()]
            if bid_modifier is not None:
                crit.bid_modifier = bid_modifier
            ops.append(op)
        results = svc.mutate_ad_group_criteria(customer_id=customer_id, operations=ops).results
        return {"success": True, "resource_names": [r.resource_name for r in results]}
    except Exception as e:
        logger.error("add_age_range_targeting error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_add_parental_status_targeting(
    refresh_token: str, customer_id: str, ad_group_id: str,
    parental_statuses: list, negative: bool = False, bid_modifier: float = None,
    login_customer_id: str = None,
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        svc = client.get_service("AdGroupCriterionService")
        ga = client.get_service("GoogleAdsService")
        if _get_ad_group_channel_type(ga, customer_id, ad_group_id) == "DEMAND_GEN":
            return {"error": _DEMAND_GEN_CRITERION_ERROR}
        ops = []
        for ps in parental_statuses:
            op = client.get_type("AdGroupCriterionOperation")
            crit = op.create
            crit.ad_group = ga.ad_group_path(customer_id, ad_group_id)
            crit.negative = negative
            crit.parental_status.type_ = client.enums.ParentalStatusTypeEnum[ps.upper()]
            if bid_modifier is not None:
                crit.bid_modifier = bid_modifier
            ops.append(op)
        results = svc.mutate_ad_group_criteria(
            customer_id=customer_id, operations=ops,
        ).results
        return {"success": True, "resource_names": [r.resource_name for r in results]}
    except Exception as e:
        logger.error("add_parental_status_targeting error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_add_household_income_targeting(
    refresh_token: str, customer_id: str, ad_group_id: str,
    income_ranges: list, negative: bool = False, bid_modifier: float = None,
    login_customer_id: str = None,
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        svc = client.get_service("AdGroupCriterionService")
        ga = client.get_service("GoogleAdsService")
        if _get_ad_group_channel_type(ga, customer_id, ad_group_id) == "DEMAND_GEN":
            return {"error": _DEMAND_GEN_CRITERION_ERROR}
        ops = []
        for ir in income_ranges:
            op = client.get_type("AdGroupCriterionOperation")
            crit = op.create
            crit.ad_group = ga.ad_group_path(customer_id, ad_group_id)
            crit.negative = negative
            crit.income_range.type_ = client.enums.IncomeRangeTypeEnum[ir.upper()]
            if bid_modifier is not None:
                crit.bid_modifier = bid_modifier
            ops.append(op)
        results = svc.mutate_ad_group_criteria(
            customer_id=customer_id, operations=ops,
        ).results
        return {"success": True, "resource_names": [r.resource_name for r in results]}
    except Exception as e:
        logger.error("add_household_income_targeting error: %s", e)
        return {"error": _friendly_ga_error(e)}


# Gap C ─ Link asset to campaign
def _sync_link_asset_to_campaign(
    refresh_token: str, customer_id: str, campaign_id: str,
    asset_resource_name: str, field_type: str,
    login_customer_id: str = None,
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        svc = client.get_service("CampaignAssetService")
        ga = client.get_service("GoogleAdsService")
        op = client.get_type("CampaignAssetOperation")
        op.create.campaign = ga.campaign_path(customer_id, campaign_id)
        op.create.asset = asset_resource_name
        op.create.field_type = client.enums.AssetFieldTypeEnum[field_type.upper()]
        rn = svc.mutate_campaign_assets(customer_id=customer_id, operations=[op]).results[0].resource_name
        return {"success": True, "resource_name": rn}
    except Exception as e:
        logger.error("link_asset_to_campaign error: %s", e)
        return {"error": _friendly_ga_error(e)}


# Gap D ─ Campaign conversion goal


def _sync_set_campaign_conversion_goal(
    refresh_token: str, customer_id: str, campaign_id: str,
    goal_category: str, biddable: bool = True, goal_origin: str = "WEBSITE",
    login_customer_id: str = None,
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        ga = client.get_service("GoogleAdsService")
        svc = client.get_service("CampaignConversionGoalService")

        # Query existing goal records — avoids hardcoding enum integers in resource name
        query = f"""
            SELECT
                campaign_conversion_goal.resource_name,
                campaign_conversion_goal.category,
                campaign_conversion_goal.origin,
                campaign_conversion_goal.biddable
            FROM campaign_conversion_goal
            WHERE campaign.id = {campaign_id}
        """
        cat_key = goal_category.upper().replace("-", "_")
        origin_key = goal_origin.upper().replace("-", "_")
        all_goals = []
        target_rn = None
        for row in ga.search(customer_id=customer_id, query=query):
            g = row.campaign_conversion_goal
            cat_name = g.category.name
            origin_name = g.origin.name
            all_goals.append(f"{cat_name}/{origin_name}")
            if cat_name == cat_key and origin_name == origin_key:
                target_rn = g.resource_name

        if not target_rn:
            return {
                "error": (
                    f"No conversion goal found for category={goal_category}, origin={goal_origin} "
                    f"on campaign {campaign_id}. Available goals: {all_goals}"
                )
            }

        op = client.get_type("CampaignConversionGoalOperation")
        op.update.resource_name = target_rn
        op.update.biddable = biddable
        op.update_mask.CopyFrom(_mask("biddable"))
        svc.mutate_campaign_conversion_goals(customer_id=customer_id, operations=[op])
        return {"success": True, "resource_name": target_rn, "biddable": biddable}
    except Exception as e:
        logger.error("set_campaign_conversion_goal error: %s", e)
        return {"error": _friendly_ga_error(e)}


# ================================================================
# DATE RANGE HELPER
# ================================================================

def _date_clause(date_range: str) -> str:
    """Return a GAQL WHERE clause fragment for segments.date.

    Accepts two formats:
      Named preset : "LAST_30_DAYS"  → "segments.date DURING LAST_30_DAYS"
      ISO date pair: "2026-01-01,2026-06-03"
                                     → "segments.date BETWEEN '2026-01-01' AND '2026-06-03'"

    Google Ads GAQL only supports these named presets:
      TODAY, YESTERDAY, LAST_7_DAYS, LAST_14_DAYS, LAST_30_DAYS,
      THIS_WEEK_SUN_TODAY, THIS_WEEK_MON_TODAY, LAST_WEEK_SUN_SAT, LAST_WEEK_MON_SUN,
      THIS_MONTH, LAST_MONTH, THIS_QUARTER, LAST_QUARTER, THIS_YEAR, LAST_YEAR, ALL_TIME
    LAST_90_DAYS is NOT a valid preset — use "2026-01-01,2026-03-31" instead.
    """
    if "," in date_range:
        start, end = date_range.split(",", 1)
        return f"segments.date BETWEEN '{start.strip()}' AND '{end.strip()}'"
    return f"segments.date DURING {date_range}"


# ================================================================
# REPORTING & ANALYTICS
# ================================================================

def _sync_get_campaign_performance(
    refresh_token: str, customer_id: str, date_range: str
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id)
        ga = client.get_service("GoogleAdsService")
        query = f"""
            SELECT
              campaign.id, campaign.name, metrics.impressions, metrics.clicks,
              metrics.cost_micros, metrics.conversions, metrics.conversions_value,
              metrics.ctr, metrics.average_cpc
            FROM campaign
            WHERE {_date_clause(date_range)}
              AND campaign.status != 'REMOVED'
            ORDER BY metrics.cost_micros DESC
        """
        results = []
        for row in ga.search(customer_id=customer_id, query=query):
            cost = row.metrics.cost_micros / 1_000_000
            conv_value = row.metrics.conversions_value
            results.append({
                "campaign_id": str(row.campaign.id), "campaign_name": row.campaign.name,
                "impressions": row.metrics.impressions, "clicks": row.metrics.clicks,
                "cost": round(cost, 2), "conversions": round(row.metrics.conversions, 2),
                "roas": round(conv_value / cost, 2) if cost > 0 else 0,
                "ctr_pct": round(row.metrics.ctr * 100, 2),
                "avg_cpc": round(row.metrics.average_cpc / 1_000_000, 2),
            })
        return {"performance": results, "date_range": date_range}
    except Exception as e:
        logger.error("get_campaign_performance error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_get_ad_group_performance(
    refresh_token: str, customer_id: str, date_range: str, campaign_id: str = None
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id)
        ga = client.get_service("GoogleAdsService")
        camp_filter = f"AND campaign.id = {campaign_id}" if campaign_id else ""
        query = f"""
            SELECT
              ad_group.id, ad_group.name, campaign.id, campaign.name,
              metrics.impressions, metrics.clicks, metrics.cost_micros,
              metrics.conversions, metrics.ctr, metrics.average_cpc
            FROM ad_group
            WHERE {_date_clause(date_range)}
              AND ad_group.status != 'REMOVED'
              {camp_filter}
            ORDER BY metrics.cost_micros DESC
        """
        results = [
            {
                "ad_group_id": str(row.ad_group.id), "ad_group_name": row.ad_group.name,
                "campaign_id": str(row.campaign.id), "campaign_name": row.campaign.name,
                "impressions": row.metrics.impressions, "clicks": row.metrics.clicks,
                "cost": round(row.metrics.cost_micros / 1_000_000, 2),
                "conversions": round(row.metrics.conversions, 2),
                "ctr_pct": round(row.metrics.ctr * 100, 2),
                "avg_cpc": round(row.metrics.average_cpc / 1_000_000, 2),
            }
            for row in ga.search(customer_id=customer_id, query=query)
        ]
        return {"performance": results, "date_range": date_range}
    except Exception as e:
        logger.error("get_ad_group_performance error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_get_ad_performance(
    refresh_token: str, customer_id: str, date_range: str, ad_group_id: str = None
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id)
        ga = client.get_service("GoogleAdsService")
        ag_filter = f"AND ad_group.id = {ad_group_id}" if ad_group_id else ""
        query = f"""
            SELECT
              ad_group_ad.ad.id, ad_group_ad.ad.name, ad_group_ad.ad.type,
              ad_group_ad.ad.responsive_search_ad.headlines,
              ad_group_ad.ad.expanded_text_ad.headline_part1,
              ad_group.id, ad_group.name, metrics.impressions, metrics.clicks,
              metrics.cost_micros, metrics.conversions, metrics.ctr, metrics.average_cpc
            FROM ad_group_ad
            WHERE {_date_clause(date_range)}
              AND ad_group_ad.status != 'REMOVED'
              {ag_filter}
            ORDER BY metrics.cost_micros DESC
        """
        results = []
        for row in ga.search(customer_id=customer_id, query=query):
            ad = row.ad_group_ad.ad
            results.append({
                "ad_id": str(ad.id),
                "ad_name": _ad_display_name(ad),
                "ad_type": ad.type_.name,
                "ad_group_id": str(row.ad_group.id), "ad_group_name": row.ad_group.name,
                "impressions": row.metrics.impressions, "clicks": row.metrics.clicks,
                "cost": round(row.metrics.cost_micros / 1_000_000, 2),
                "conversions": round(row.metrics.conversions, 2),
                "ctr_pct": round(row.metrics.ctr * 100, 2),
                "avg_cpc": round(row.metrics.average_cpc / 1_000_000, 2),
            })
        return {"performance": results, "date_range": date_range}
    except Exception as e:
        logger.error("get_ad_performance error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_get_keyword_performance(
    refresh_token: str, customer_id: str, date_range: str, ad_group_id: str = None
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id)
        ga = client.get_service("GoogleAdsService")
        ag_filter = f"AND ad_group.id = {ad_group_id}" if ad_group_id else ""
        query = f"""
            SELECT
              ad_group_criterion.criterion_id, ad_group_criterion.keyword.text,
              ad_group_criterion.keyword.match_type, ad_group.id, ad_group.name,
              metrics.impressions, metrics.clicks, metrics.cost_micros,
              metrics.conversions, metrics.ctr, metrics.average_cpc
            FROM keyword_view
            WHERE {_date_clause(date_range)}
              AND ad_group_criterion.status != 'REMOVED'
              {ag_filter}
            ORDER BY metrics.cost_micros DESC
        """
        results = [
            {
                "criterion_id": str(row.ad_group_criterion.criterion_id),
                "keyword_text": row.ad_group_criterion.keyword.text,
                "match_type": row.ad_group_criterion.keyword.match_type.name,
                "ad_group_id": str(row.ad_group.id), "ad_group_name": row.ad_group.name,
                "impressions": row.metrics.impressions, "clicks": row.metrics.clicks,
                "cost": round(row.metrics.cost_micros / 1_000_000, 2),
                "conversions": round(row.metrics.conversions, 2),
                "ctr_pct": round(row.metrics.ctr * 100, 2),
                "avg_cpc": round(row.metrics.average_cpc / 1_000_000, 2),
            }
            for row in ga.search(customer_id=customer_id, query=query)
        ]
        return {"performance": results, "date_range": date_range}
    except Exception as e:
        logger.error("get_keyword_performance error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_get_performance_by_device(
    refresh_token: str, customer_id: str, date_range: str, campaign_id: str = None
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id)
        ga = client.get_service("GoogleAdsService")
        camp_filter = f"AND campaign.id = {campaign_id}" if campaign_id else ""
        query = f"""
            SELECT
              segments.device, campaign.id, campaign.name,
              metrics.impressions, metrics.clicks, metrics.cost_micros,
              metrics.conversions, metrics.ctr
            FROM campaign
            WHERE {_date_clause(date_range)}
              {camp_filter}
            ORDER BY metrics.cost_micros DESC
        """
        results = [
            {
                "device": row.segments.device.name,
                "campaign_id": str(row.campaign.id), "campaign_name": row.campaign.name,
                "impressions": row.metrics.impressions, "clicks": row.metrics.clicks,
                "cost": round(row.metrics.cost_micros / 1_000_000, 2),
                "conversions": round(row.metrics.conversions, 2),
                "ctr_pct": round(row.metrics.ctr * 100, 2),
            }
            for row in ga.search(customer_id=customer_id, query=query)
        ]
        return {"performance": results, "date_range": date_range}
    except Exception as e:
        logger.error("get_performance_by_device error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_get_performance_by_date(
    refresh_token: str, customer_id: str, date_range: str, campaign_id: str = None
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id)
        ga = client.get_service("GoogleAdsService")
        camp_filter = f"AND campaign.id = {campaign_id}" if campaign_id else ""
        query = f"""
            SELECT
              segments.date, metrics.impressions, metrics.clicks,
              metrics.cost_micros, metrics.conversions, metrics.ctr
            FROM campaign
            WHERE {_date_clause(date_range)}
              {camp_filter}
            ORDER BY segments.date
        """
        results = [
            {
                "date": row.segments.date,
                "impressions": row.metrics.impressions, "clicks": row.metrics.clicks,
                "cost": round(row.metrics.cost_micros / 1_000_000, 2),
                "conversions": round(row.metrics.conversions, 2),
                "ctr_pct": round(row.metrics.ctr * 100, 2),
            }
            for row in ga.search(customer_id=customer_id, query=query)
        ]
        return {"performance": results, "date_range": date_range}
    except Exception as e:
        logger.error("get_performance_by_date error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_get_search_terms_report(
    refresh_token: str, customer_id: str, date_range: str, campaign_id: str = None,
    login_customer_id: str = None,
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        ga = client.get_service("GoogleAdsService")
        camp_filter = f"AND campaign.id = {campaign_id}" if campaign_id else ""
        query = f"""
            SELECT
              search_term_view.search_term, search_term_view.status,
              campaign.id, campaign.name, ad_group.id, ad_group.name,
              metrics.impressions, metrics.clicks, metrics.cost_micros,
              metrics.conversions, metrics.ctr
            FROM search_term_view
            WHERE {_date_clause(date_range)}
              {camp_filter}
            ORDER BY metrics.impressions DESC
        """
        results = [
            {
                "search_term": row.search_term_view.search_term,
                "status": row.search_term_view.status.name,
                "campaign_id": str(row.campaign.id), "campaign_name": row.campaign.name,
                "ad_group_id": str(row.ad_group.id), "ad_group_name": row.ad_group.name,
                "impressions": row.metrics.impressions, "clicks": row.metrics.clicks,
                "cost": round(row.metrics.cost_micros / 1_000_000, 2),
                "conversions": round(row.metrics.conversions, 2),
                "ctr_pct": round(row.metrics.ctr * 100, 2),
            }
            for row in ga.search(customer_id=customer_id, query=query)
        ]
        return {"search_terms": results, "date_range": date_range}
    except Exception as e:
        logger.error("get_search_terms_report error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_get_performance_by_location(
    refresh_token: str, customer_id: str, date_range: str, campaign_id: str = None
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id)
        ga = client.get_service("GoogleAdsService")
        camp_filter = f"AND campaign.id = {campaign_id}" if campaign_id else ""
        query = f"""
            SELECT
              geographic_view.country_criterion_id, geographic_view.location_type,
              campaign.id, campaign.name,
              metrics.impressions, metrics.clicks, metrics.cost_micros,
              metrics.conversions, metrics.ctr
            FROM geographic_view
            WHERE {_date_clause(date_range)}
              {camp_filter}
            ORDER BY metrics.cost_micros DESC
        """
        rows = list(ga.search(customer_id=customer_id, query=query))

        # Resolve criterion IDs → human-readable names in one batch query
        criterion_ids = {str(r.geographic_view.country_criterion_id) for r in rows}
        geo_name_map = {}
        if criterion_ids:
            ids_str = ", ".join(criterion_ids)
            geo_query = (
                f"SELECT geo_target_constant.id, geo_target_constant.name, "
                f"geo_target_constant.country_code "
                f"FROM geo_target_constant "
                f"WHERE geo_target_constant.id IN ({ids_str})"
            )
            for gr in ga.search(customer_id=customer_id, query=geo_query):
                gtc = gr.geo_target_constant
                geo_name_map[str(gtc.id)] = {
                    "name": gtc.name,
                    "country_code": gtc.country_code,
                }

        results = []
        for row in rows:
            cid = str(row.geographic_view.country_criterion_id)
            geo_info = geo_name_map.get(cid, {})
            results.append({
                "country_criterion_id": cid,
                "country_name": geo_info.get("name", cid),
                "country_code": geo_info.get("country_code", ""),
                "location_type": row.geographic_view.location_type.name,
                "campaign_id": str(row.campaign.id), "campaign_name": row.campaign.name,
                "impressions": row.metrics.impressions, "clicks": row.metrics.clicks,
                "cost": round(row.metrics.cost_micros / 1_000_000, 2),
                "conversions": round(row.metrics.conversions, 2),
                "ctr_pct": round(row.metrics.ctr * 100, 2),
            })
        return {"performance": results, "date_range": date_range}
    except Exception as e:
        logger.error("get_performance_by_location error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_run_gaql_query(refresh_token: str, customer_id: str, query: str, login_customer_id: str = None) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        ga = client.get_service("GoogleAdsService")
        rows = [_google_ads_row_to_dict(row) for row in ga.search(customer_id=customer_id, query=query)]
        return {"rows": rows, "count": len(rows)}
    except Exception as e:
        logger.error("run_gaql_query error: %s", e)
        return {"error": _friendly_ga_error(e)}


# ================================================================
# RECOMMENDATIONS
# ================================================================

def _sync_list_recommendations(
    refresh_token: str, customer_id: str, recommendation_type: str = None,
    login_customer_id: str = None,
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        ga = client.get_service("GoogleAdsService")
        type_filter = f"AND recommendation.type = '{recommendation_type}'" if recommendation_type else ""
        # recommendation.impact.base_metrics.* / potential_metrics.* (impressions,
        # clicks) are NOT selectable in GAQL — the API rejects them as "Unrecognized
        # fields". Select only what the schema accepts (resource_name + type).
        query = f"""
            SELECT
              recommendation.resource_name, recommendation.type
            FROM recommendation
            WHERE recommendation.dismissed = false {type_filter}
        """
        recommendations = [
            {
                "resource_name": row.recommendation.resource_name,
                "type": row.recommendation.type_.name,
            }
            for row in ga.search(customer_id=customer_id, query=query)
        ]
        return {"recommendations": recommendations}
    except Exception as e:
        logger.error("list_recommendations error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_apply_recommendation(
    refresh_token: str, customer_id: str, recommendation_resource_name: str,
    login_customer_id: str = None,
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        svc = client.get_service("RecommendationService")
        op = client.get_type("ApplyRecommendationOperation")
        op.resource_name = recommendation_resource_name
        response = svc.apply_recommendation(customer_id=customer_id, operations=[op])
        return {"success": True, "results": [r.resource_name for r in response.results]}
    except Exception as e:
        logger.error("apply_recommendation error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_dismiss_recommendation(
    refresh_token: str, customer_id: str, recommendation_resource_name: str,
    login_customer_id: str = None,
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        svc = client.get_service("RecommendationService")
        request = client.get_type("DismissRecommendationRequest")
        request.customer_id = customer_id
        op = request.operations.add()
        op.resource_name = recommendation_resource_name
        svc.dismiss_recommendation(request=request)
        return {"success": True}
    except Exception as e:
        logger.error("dismiss_recommendation error: %s", e)
        return {"error": _friendly_ga_error(e)}


# ================================================================
# KEYWORD IDEAS
# ================================================================

def _sync_get_keyword_ideas(
    refresh_token: str, customer_id: str, keywords: list = None,
    language_id: str = "1000", location_ids: list = None, page_url: str = None,
    login_customer_id: str = None,
) -> dict:
    """Generate keyword ideas (Google's Keyword Planner) from a landing-page URL,
    a few seed keywords, or both — mirroring the "Get keyword suggestions" panel
    in Google Ads Manager.

    GenerateKeywordIdeas requires exactly ONE seed oneof:
      - keywords + page_url → keyword_and_url_seed
      - page_url only       → url_seed
      - keywords only       → keyword_seed
    """
    keywords = [k for k in (keywords or []) if str(k).strip()]
    page_url = (page_url or "").strip() or None
    if not keywords and not page_url:
        return {"error": "Provide a landing page URL, seed keywords, or both to generate ideas."}
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        svc = client.get_service("KeywordPlanIdeaService")
        request = client.get_type("GenerateKeywordIdeasRequest")
        request.customer_id = customer_id
        request.language = f"languageConstants/{language_id}"
        for loc_id in (location_ids or []):
            request.geo_target_constants.append(f"geoTargetConstants/{loc_id}")
        # Pick the seed oneof — only one may be set.
        if keywords and page_url:
            request.keyword_and_url_seed.url = page_url
            request.keyword_and_url_seed.keywords.extend(keywords)
        elif page_url:
            request.url_seed.url = page_url
        else:
            request.keyword_seed.keywords.extend(keywords)
        ideas = [
            {
                "keyword": idea.text,
                "avg_monthly_searches": idea.keyword_idea_metrics.avg_monthly_searches,
                "competition": idea.keyword_idea_metrics.competition.name,
                "competition_index": idea.keyword_idea_metrics.competition_index,
                "low_top_of_page_bid_micros": idea.keyword_idea_metrics.low_top_of_page_bid_micros,
                "high_top_of_page_bid_micros": idea.keyword_idea_metrics.high_top_of_page_bid_micros,
            }
            for idea in svc.generate_keyword_ideas(request=request)
        ]
        return {"keyword_ideas": ideas}
    except Exception as e:
        err_str = str(e)
        # A bad/unreachable URL seed is the most common user-facing failure.
        if page_url and ("URL" in err_str.upper() or "CRAWL" in err_str.upper()):
            return {"error": f"Couldn't read keyword ideas from '{page_url}'. Check the URL is public, or try seed keywords instead. ({err_str})"}
        logger.error("get_keyword_ideas error: %s", e)
        return {"error": err_str}


# ================================================================
# CONVERSION TRACKING
# ================================================================

def _sync_list_conversions(refresh_token: str, customer_id: str, login_customer_id: str = None) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        ga = client.get_service("GoogleAdsService")
        query = """
            SELECT
              conversion_action.id, conversion_action.name, conversion_action.status,
              conversion_action.type, conversion_action.category,
              conversion_action.counting_type,
              conversion_action.value_settings.default_value,
              conversion_action.value_settings.always_use_default_value
            FROM conversion_action
        """
        conversions = [
            {
                "id": str(row.conversion_action.id), "name": row.conversion_action.name,
                "status": row.conversion_action.status.name,
                "type": row.conversion_action.type_.name,
                "category": row.conversion_action.category.name,
                "counting_type": row.conversion_action.counting_type.name,
                "default_value": row.conversion_action.value_settings.default_value,
            }
            for row in ga.search(customer_id=customer_id, query=query)
        ]
        return {"conversion_actions": conversions}
    except Exception as e:
        logger.error("list_conversions error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_create_conversion_action(
    refresh_token: str, customer_id: str, name: str,
    category: str = "DEFAULT", type_: str = "WEBPAGE",
    default_value: float = 0.0, counting_type: str = "ONE_PER_CLICK",
    login_customer_id: str = None,
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        svc = client.get_service("ConversionActionService")
        op = client.get_type("ConversionActionOperation")
        ca = op.create
        ca.name = name
        ca.type_ = client.enums.ConversionActionTypeEnum[type_]
        ca.category = client.enums.ConversionActionCategoryEnum[category]
        ca.status = client.enums.ConversionActionStatusEnum.ENABLED
        ca.counting_type = client.enums.ConversionActionCountingTypeEnum[counting_type]
        ca.value_settings.default_value = default_value
        ca.value_settings.always_use_default_value = True
        rn = svc.mutate_conversion_actions(customer_id=customer_id, operations=[op]).results[0].resource_name
        return {"success": True, "resource_name": rn}
    except Exception as e:
        logger.error("create_conversion_action error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_get_conversion_performance(
    refresh_token: str, customer_id: str, date_range: str,
    login_customer_id: str = None,
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        ga = client.get_service("GoogleAdsService")

        # cost_micros is PROHIBITED alongside segments.conversion_action — fetch separately.
        conv_query = f"""
            SELECT
              conversion_action.id, conversion_action.name,
              metrics.conversions, metrics.conversions_value,
              metrics.cost_per_conversion, metrics.conversion_rate
            FROM conversion_action
            WHERE {_date_clause(date_range)}
            ORDER BY metrics.conversions DESC
        """
        cost_query = f"""
            SELECT metrics.cost_micros
            FROM campaign
            WHERE {_date_filter(date_range)}
        """

        agg: dict[str, dict] = {}
        for row in ga.search(customer_id=customer_id, query=conv_query):
            m = row.metrics
            name = row.segments.conversion_action_name
            rn = row.segments.conversion_action
            if name not in agg:
                agg[name] = {
                    "conversion_action_resource_name": rn,
                    "conversion_action_name": name,
                    "conversions": 0.0,
                    "conversions_value": 0.0,
                }
            agg[name]["conversions"] += m.conversions
            agg[name]["conversions_value"] += m.conversions_value

        total_cost_micros = sum(
            row.metrics.cost_micros
            for row in ga.search(customer_id=customer_id, query=cost_query)
        )

        results = [
            {
                "conversion_action_resource_name": e["conversion_action_resource_name"],
                "conversion_action_name": e["conversion_action_name"],
                "conversions": round(e["conversions"], 2),
                "conversions_value": round(e["conversions_value"], 2),
            }
            for e in sorted(agg.values(), key=lambda x: x["conversions"], reverse=True)
        ]
        return {
            "conversion_performance": results,
            "total_spend": round(total_cost_micros / 1_000_000, 2),
            "date_range": date_range,
        }
    except Exception as e:
        logger.error("get_conversion_performance error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _ga_is_pct(v) -> float:
    """Google returns impression-share metrics as a 0-1 fraction (and leaves the
    field unset when volume is below its privacy threshold). Present as a percent."""
    try:
        return round(float(v) * 100, 1)
    except (TypeError, ValueError):
        return 0.0


def _sync_get_impression_share(
    refresh_token: str, customer_id: str, level: str, date_range: str, campaign_id: str = None
) -> dict:
    """Search impression share + where it's being lost (budget vs rank) — the
    evidence for 'is this winner budget-constrained?' and 'why did CPC rise?'.
    Campaign or ad_group level (Google does not expose IS at ad/keyword level in
    the same shape). Search/Shopping only — Display/Video rows return 0."""
    level = (level or "campaign").lower()
    if level not in ("campaign", "ad_group"):
        return {"error": "impression share is available at campaign | ad_group level only"}
    resource, id_field, name_field = (
        ("campaign", "campaign.id", "campaign.name") if level == "campaign"
        else ("ad_group", "ad_group.id", "ad_group.name")
    )
    try:
        client = _build_client(refresh_token)
        ga = client.get_service("GoogleAdsService")
        camp_filter = f"AND campaign.id = {campaign_id}" if campaign_id else ""
        query = f"""
            SELECT
              {id_field}, {name_field}, metrics.impressions,
              metrics.search_impression_share,
              metrics.search_budget_lost_impression_share,
              metrics.search_rank_lost_impression_share,
              metrics.search_top_impression_share,
              metrics.search_absolute_top_impression_share
            FROM {resource}
            WHERE {_date_clause(date_range)}
              AND {resource}.status != 'REMOVED'
              {camp_filter}
            ORDER BY metrics.impressions DESC
        """
        results = []
        for row in ga.search(customer_id=customer_id, query=query):
            m = row.metrics
            ent = getattr(row, resource)
            results.append({
                f"{level}_id": str(ent.id), f"{level}_name": ent.name,
                "impressions": m.impressions,
                "search_impression_share_pct":          _ga_is_pct(m.search_impression_share),
                "lost_is_budget_pct":                   _ga_is_pct(m.search_budget_lost_impression_share),
                "lost_is_rank_pct":                     _ga_is_pct(m.search_rank_lost_impression_share),
                "top_impression_share_pct":             _ga_is_pct(m.search_top_impression_share),
                "absolute_top_impression_share_pct":    _ga_is_pct(m.search_absolute_top_impression_share),
            })
        return {"impression_share": results, "level": level, "date_range": date_range,
                "note": "0% may mean 'below Google's reporting threshold', not literally zero. Search/Shopping only."}
    except Exception as e:
        logger.error("get_impression_share error: %s", e)
        return {"error": str(e)}


def _sync_get_quality_score(
    refresh_token: str, customer_id: str, date_range: str, ad_group_id: str = None
) -> dict:
    """Per-keyword Quality Score and its three components (expected CTR, ad
    relevance, landing-page experience) — the evidence for 'why is my CPC high /
    my keyword under-serving?'. Keyword level only."""
    try:
        client = _build_client(refresh_token)
        ga = client.get_service("GoogleAdsService")
        ag_filter = f"AND ad_group.id = {ad_group_id}" if ad_group_id else ""
        query = f"""
            SELECT
              ad_group_criterion.criterion_id, ad_group_criterion.keyword.text,
              ad_group_criterion.keyword.match_type, ad_group.id, ad_group.name,
              ad_group_criterion.quality_info.quality_score,
              ad_group_criterion.quality_info.creative_quality_score,
              ad_group_criterion.quality_info.search_predicted_ctr,
              ad_group_criterion.quality_info.post_click_quality_score,
              metrics.impressions, metrics.clicks, metrics.average_cpc
            FROM keyword_view
            WHERE {_date_clause(date_range)}
              AND ad_group_criterion.status != 'REMOVED'
              {ag_filter}
            ORDER BY metrics.impressions DESC
        """
        results = []
        for row in ga.search(customer_id=customer_id, query=query):
            qi = row.ad_group_criterion.quality_info
            results.append({
                "criterion_id": str(row.ad_group_criterion.criterion_id),
                "keyword_text": row.ad_group_criterion.keyword.text,
                "match_type": row.ad_group_criterion.keyword.match_type.name,
                "ad_group_id": str(row.ad_group.id), "ad_group_name": row.ad_group.name,
                "quality_score": qi.quality_score or None,
                "expected_ctr": qi.search_predicted_ctr.name if qi.search_predicted_ctr else None,
                "ad_relevance": qi.creative_quality_score.name if qi.creative_quality_score else None,
                "landing_page_experience": qi.post_click_quality_score.name if qi.post_click_quality_score else None,
                "impressions": row.metrics.impressions, "clicks": row.metrics.clicks,
                "avg_cpc": round(row.metrics.average_cpc / 1_000_000, 2),
            })
        return {"quality_scores": results, "date_range": date_range,
                "note": "Components are BELOW_AVERAGE / AVERAGE / ABOVE_AVERAGE. quality_score is 1-10 (null if not enough data)."}
    except Exception as e:
        logger.error("get_quality_score error: %s", e)
        return {"error": str(e)}


# ================================================================
# ASYNC WRAPPERS
# ================================================================

async def get_accessible_customers(refresh_token: str) -> dict:
    return await asyncio.to_thread(_sync_get_accessible_customers, refresh_token)

async def get_account(refresh_token: str, customer_id: str, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_get_account, refresh_token, customer_id, login_customer_id)

async def get_qc_details(refresh_token: str, customer_id: str, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_get_qc_details, refresh_token, customer_id, login_customer_id)


async def get_tree_page(refresh_token: str, customer_id: str, **kwargs) -> dict:
    return await asyncio.to_thread(_sync_get_tree_page, refresh_token, customer_id, **kwargs)

async def list_account_budgets(refresh_token: str, customer_id: str, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_list_account_budgets, refresh_token, customer_id, login_customer_id)

async def list_customer_clients(refresh_token: str, customer_id: str, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_list_customer_clients, refresh_token, customer_id, login_customer_id)

async def get_billing_info(refresh_token: str, customer_id: str, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_get_billing_info, refresh_token, customer_id, login_customer_id)

async def get_campaigns(refresh_token: str, customer_id: str, name_filter: str = None, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_get_campaigns, refresh_token, customer_id, name_filter, login_customer_id)

async def get_campaign(refresh_token: str, customer_id: str, campaign_id: str, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_get_campaign, refresh_token, customer_id, campaign_id, login_customer_id)

async def get_campaign_budget(refresh_token: str, customer_id: str, campaign_id: str, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_get_campaign_budget, refresh_token, customer_id, campaign_id, login_customer_id)

async def get_campaign_status(refresh_token: str, customer_id: str, campaign_id: str, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_get_campaign_status, refresh_token, customer_id, campaign_id, login_customer_id)

async def create_campaign(
    refresh_token: str, customer_id: str, name: str, budget_amount_micros: int,
    advertising_channel_type: str = "SEARCH", status: str = "PAUSED",
    start_date: str = None, end_date: str = None,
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
    return await asyncio.to_thread(
        _sync_create_campaign, refresh_token, customer_id, name, budget_amount_micros,
        advertising_channel_type, status, start_date, end_date,
        contains_eu_political_advertising, bidding_strategy,
        target_cpa_micros, target_roas, target_spend_micros,
        target_impression_share_location, location_fraction_micros,
        cpc_bid_ceiling_micros,
        advertising_channel_sub_type, merchant_id, feed_label, campaign_priority,
        app_id, app_store, app_bidding_goal, budget_type, enable_ai_max,
        login_customer_id,
    )



def _sync_create_performance_max_campaign(
    refresh_token: str,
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
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        blocked = _manager_create_blocked(customer_id)
        if blocked:
            return {"error": blocked}
        ga_svc = client.get_service("GoogleAdsService")

        prefix = f"customers/{customer_id}"
        budget_tmp = f"{prefix}/campaignBudgets/-1"
        campaign_tmp = f"{prefix}/campaigns/-2"
        asset_group_tmp = f"{prefix}/assetGroups/-3"
        ops = []
        asset_create_ops = []   # phase 2: asset_operation.create for text assets
        asset_link_ops = []     # phase 3: asset_group_asset_operation.create for all assets
        asset_idx = -10         # rolling temp index for new text assets

        # --- Phase 1a: Campaign Budget ---
        op = client.get_type("MutateOperation")
        b = op.campaign_budget_operation.create
        b.resource_name = budget_tmp
        b.name = f"PMax Budget {name} {int(time.time())}"
        b.amount_micros = budget_amount_micros
        b.delivery_method = client.enums.BudgetDeliveryMethodEnum.STANDARD
        b.explicitly_shared = False
        ops.append(op)

        # --- Phase 1b: Campaign ---
        op = client.get_type("MutateOperation")
        c = op.campaign_operation.create
        c.resource_name = campaign_tmp
        c.name = name
        c.advertising_channel_type = client.enums.AdvertisingChannelTypeEnum.PERFORMANCE_MAX
        c.status = client.enums.CampaignStatusEnum[status]
        c.campaign_budget = budget_tmp
        c._pb.brand_guidelines_enabled = brand_guidelines_enabled
        _set_eu_political_advertising(client, c, contains_eu_political_advertising)
        # PMax requires a bidding strategy. Setting via _pb bypasses
        # proto-plus optional-float default-value suppression (0.0 won't serialize otherwise).
        c._pb.maximize_conversion_value.target_roas = 0.0
        ops.append(op)

        # --- Phase 1c: Asset Group (position 3, per Google PMax spec) ---
        # Google defers minimum-asset-count validation to after all ops in the
        # mutate are applied, so this succeeds with zero assets initially.
        op = client.get_type("MutateOperation")
        ag = op.asset_group_operation.create
        ag.resource_name = asset_group_tmp
        ag.name = f"{name} Asset Group"
        ag.campaign = campaign_tmp
        ag.final_urls.append(final_url)
        ag.status = client.enums.AssetGroupStatusEnum.ENABLED
        ops.append(op)

        def _add_text_asset(text: str, field_type):
            nonlocal asset_idx
            try:
                tmp_rn = f"{prefix}/assets/{asset_idx}"
                asset_idx -= 1
                op = client.get_type("MutateOperation")
                op.asset_operation.create.resource_name = tmp_rn
                op.asset_operation.create.text_asset.text = text
                asset_create_ops.append(op)
                op = client.get_type("MutateOperation")
                aga = op.asset_group_asset_operation.create
                aga.asset_group = asset_group_tmp
                aga.asset = tmp_rn
                aga.field_type = field_type
                asset_link_ops.append(op)
            except Exception as e:
                logger.error("_add_text_asset error (text=%r, field_type=%s): %s", text, field_type, e)
                raise

        def _link_asset(resource_name: str, field_type):
            try:
                op = client.get_type("MutateOperation")
                aga = op.asset_group_asset_operation.create
                aga.asset_group = asset_group_tmp
                aga.asset = resource_name
                aga.field_type = field_type
                asset_link_ops.append(op)
            except Exception as e:
                logger.error("_link_asset error (resource_name=%r, field_type=%s): %s", resource_name, field_type, e)
                raise

        # --- Business name (required for PMax) ---
        _add_text_asset(business_name, client.enums.AssetFieldTypeEnum.BUSINESS_NAME)

        # --- Short headlines (≤30 chars, min 3) ---
        for h in headlines:
            _add_text_asset(h, client.enums.AssetFieldTypeEnum.HEADLINE)

        # --- Long headlines (≤90 chars, min 1) ---
        for h in long_headlines:
            _add_text_asset(h, client.enums.AssetFieldTypeEnum.LONG_HEADLINE)

        # --- Descriptions (≤90 chars, min 2) ---
        for d in descriptions:
            _add_text_asset(d, client.enums.AssetFieldTypeEnum.DESCRIPTION)

        # --- Landscape marketing images — pre-uploaded resource names ---
        for rn in marketing_image_resource_names:
            _link_asset(rn, client.enums.AssetFieldTypeEnum.MARKETING_IMAGE)

        # --- Square marketing images — pre-uploaded resource names ---
        for rn in square_image_resource_names:
            _link_asset(rn, client.enums.AssetFieldTypeEnum.SQUARE_MARKETING_IMAGE)

        # --- Logo assets — pre-uploaded resource names ---
        for rn in logo_resource_names:
            _link_asset(rn, client.enums.AssetFieldTypeEnum.LOGO)

        # --- Video assets (optional) — YouTube video resource names ---
        for rn in (video_resource_names or []):
            _link_asset(rn, client.enums.AssetFieldTypeEnum.YOUTUBE_VIDEO)

        # Final order: budget → campaign → asset_group → asset creates → asset links
        ops.extend(asset_create_ops)
        ops.extend(asset_link_ops)

        response = ga_svc.mutate(customer_id=customer_id, mutate_operations=ops)

        campaign_rn = None
        for result in response.mutate_operation_responses:
            r = getattr(result, "campaign_result", None)
            if r and r.resource_name:
                campaign_rn = r.resource_name
                break

        return {"success": True, "campaign_resource_name": campaign_rn}

    except Exception as e:
        logger.error("create_performance_max_campaign error: %s", e)
        return {"error": _friendly_ga_error(e)}


async def create_performance_max_campaign(
    refresh_token: str,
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
    return await asyncio.to_thread(
        _sync_create_performance_max_campaign,
        refresh_token, customer_id, name, budget_amount_micros,
        final_url, business_name, headlines, long_headlines, descriptions,
        marketing_image_resource_names, square_image_resource_names,
        logo_resource_names, status,
        brand_guidelines_enabled, contains_eu_political_advertising,
        video_resource_names,
        login_customer_id,
    )


def _sync_add_pmax_audience_signal(
    refresh_token: str, customer_id: str, asset_group_id: str,
    audience_resource_name: str = None, search_theme_text: str = None,
    login_customer_id: str = None,
) -> dict:
    if not audience_resource_name and not search_theme_text:
        return {"error": "Provide either audience_resource_name or search_theme_text"}
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        svc = client.get_service("AssetGroupSignalService")
        op = client.get_type("AssetGroupSignalOperation")
        sig = op.create
        sig.asset_group = f"customers/{customer_id}/assetGroups/{asset_group_id}"
        if audience_resource_name:
            sig._pb.audience.audience = audience_resource_name
        else:
            sig._pb.search_theme.text = search_theme_text
        rn = svc.mutate_asset_group_signals(customer_id=customer_id, operations=[op]).results[0].resource_name
        return {"success": True, "resource_name": rn}
    except Exception as e:
        logger.error("add_pmax_audience_signal error: %s", e)
        return {"error": _friendly_ga_error(e)}


async def add_pmax_audience_signal(
    refresh_token: str, customer_id: str, asset_group_id: str,
    audience_resource_name: str = None, search_theme_text: str = None,
    login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(
        _sync_add_pmax_audience_signal,
        refresh_token, customer_id, asset_group_id,
        audience_resource_name, search_theme_text,
        login_customer_id,
    )


def _sync_add_campaign_asset(
    refresh_token: str, customer_id: str, campaign_id: str,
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
    """Create a campaign-level CampaignAsset and link it, in one atomic mutate.

    Supports CALLOUT / STRUCTURED_SNIPPET / SITELINK. CampaignAsset is generic to
    any campaign channel type (not PMax-exclusive). CALLOUT accepts multiple texts
    (one asset each). Assets are permanent once created (no API delete)."""
    try:
        atype = (asset_type or "").strip().upper()
        client = _build_client(refresh_token, customer_id, login_customer_id)
        ga = client.get_service("GoogleAdsService")
        camp_path = ga.campaign_path(customer_id, campaign_id)
        field_enum = client.enums.AssetFieldTypeEnum
        ops = []
        idx = 0

        def _link(tmp_rn, field_type):
            l_mo = client.get_type("MutateOperation")
            link = l_mo.campaign_asset_operation.create
            link.campaign = camp_path
            link.asset = tmp_rn
            link.field_type = field_enum[field_type]
            ops.append(l_mo)

        if atype == "CALLOUT":
            texts = [str(t).strip() for t in (callout_texts or []) if str(t).strip()]
            if not texts:
                return {"error": "CALLOUT requires at least one callout text"}
            bad = [t for t in texts if len(t) > 25]
            if bad:
                return {"error": f"Callout text must be <=25 chars each. Too long: {bad}"}
            for t in texts:
                tmp = f"customers/{customer_id}/assets/{-(idx + 1)}"
                a_mo = client.get_type("MutateOperation")
                a_mo.asset_operation.create.resource_name = tmp
                a_mo._pb.asset_operation.create.callout_asset.callout_text = t
                ops.append(a_mo)
                _link(tmp, "CALLOUT")
                idx += 1

        elif atype == "STRUCTURED_SNIPPET":
            header = (structured_snippet_header or "").strip()
            vals = [str(v).strip() for v in (structured_snippet_values or []) if str(v).strip()]
            uniq = list(dict.fromkeys(vals))
            if not header:
                return {"error": "STRUCTURED_SNIPPET requires a header"}
            if not (3 <= len(uniq) <= 10):
                return {"error": f"STRUCTURED_SNIPPET requires 3-10 unique values, got {len(uniq)}"}
            bad = [v for v in uniq if len(v) > 25]
            if bad:
                return {"error": f"Snippet values must be <=25 chars each. Too long: {bad}"}
            tmp = f"customers/{customer_id}/assets/-1"
            a_mo = client.get_type("MutateOperation")
            a_mo.asset_operation.create.resource_name = tmp
            ss = a_mo._pb.asset_operation.create.structured_snippet_asset
            ss.header = header
            ss.values.extend(uniq)
            ops.append(a_mo)
            _link(tmp, "STRUCTURED_SNIPPET")

        elif atype == "SITELINK":
            link_text = (sitelink_link_text or "").strip()
            final_url = (sitelink_final_url or "").strip()
            d1 = (sitelink_description1 or "").strip()
            d2 = (sitelink_description2 or "").strip()
            if not link_text:
                return {"error": "SITELINK requires link_text"}
            if len(link_text) > 25:
                return {"error": f"Sitelink link_text must be <=25 chars, got {len(link_text)}"}
            if not final_url:
                return {"error": "SITELINK requires a final_url"}
            # Google requires both descriptions together, or neither.
            if bool(d1) != bool(d2):
                return {"error": "Sitelink descriptions must be set together (both or neither)."}
            tmp = f"customers/{customer_id}/assets/-1"
            a_mo = client.get_type("MutateOperation")
            create = a_mo.asset_operation.create
            create.resource_name = tmp
            create.final_urls.append(final_url)
            sl = a_mo._pb.asset_operation.create.sitelink_asset
            sl.link_text = link_text
            if d1:
                sl.description1 = d1
            if d2:
                sl.description2 = d2
            ops.append(a_mo)
            _link(tmp, "SITELINK")

        else:
            return {
                "error": (
                    f"Unsupported asset_type '{asset_type}'. "
                    f"Supported: CALLOUT, STRUCTURED_SNIPPET, SITELINK"
                )
            }

        resp = ga.mutate(customer_id=customer_id, mutate_operations=ops)
        links = [
            r.campaign_asset_result.resource_name
            for r in resp.mutate_operation_responses
            if r._pb.HasField("campaign_asset_result")
        ]
        return {"success": True, "resource_names": links, "asset_type": atype}
    except Exception as e:
        logger.error("add_campaign_asset error: %s", e)
        return {"error": _friendly_ga_error(e)}


async def add_campaign_asset(
    refresh_token: str, customer_id: str, campaign_id: str,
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
    return await asyncio.to_thread(
        _sync_add_campaign_asset,
        refresh_token, customer_id, campaign_id, asset_type,
        callout_texts, structured_snippet_header, structured_snippet_values,
        sitelink_link_text, sitelink_description1, sitelink_description2,
        sitelink_final_url, login_customer_id,
    )


# ================================================================
# CUSTOMER AUDIENCE (Demand Gen)
# ================================================================


def _sync_create_customer_audience(
    refresh_token: str,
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
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        svc = client.get_service("AudienceService")
        ga = client.get_service("GoogleAdsService")

        op = client.get_type("AudienceOperation")
        audience = op.create
        audience.name = name
        if description:
            audience.description = description
        audience.scope = client.enums.AudienceScopeEnum["CUSTOMER"]

        aud_pb = audience._pb

        if gender_types:
            dim = aud_pb.dimensions.add()
            for g in gender_types:
                dim.gender.genders.append(client.enums.GenderTypeEnum[g.upper()].value)

        if min_age is not None or max_age is not None:
            dim = aud_pb.dimensions.add()
            age_range = dim.age.age_ranges.add()
            if min_age is not None:
                age_range.min_age = min_age
            if max_age is not None:
                age_range.max_age = max_age

        if parental_statuses:
            dim = aud_pb.dimensions.add()
            for ps in parental_statuses:
                dim.parental_status.parental_statuses.append(
                    client.enums.ParentalStatusTypeEnum[ps.upper()].value
                )

        if household_incomes:
            dim = aud_pb.dimensions.add()
            for hi in household_incomes:
                dim.household_income.income_ranges.append(
                    client.enums.IncomeRangeTypeEnum[hi.upper()].value
                )

        if user_list_ids:
            for ul_id in user_list_ids:
                dim = aud_pb.dimensions.add()
                dim.user_list.user_list = ga.user_list_path(customer_id, ul_id)

        response = svc.mutate_audiences(customer_id=customer_id, operations=[op])
        rn = response.results[0].resource_name
        return {"success": True, "resource_name": rn, "audience_id": rn.split("/")[-1]}
    except GoogleAdsException as ex:
        errors = [e.message for e in ex.failure.errors]
        logger.error("create_customer_audience GoogleAdsException: %s", errors)
        return {"error": "; ".join(errors)}
    except Exception as e:
        logger.error("create_customer_audience error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_attach_audience_to_demand_gen_ad_group(
    refresh_token: str,
    customer_id: str,
    ad_group_id: str,
    audience_resource_name: str,
    login_customer_id: str = None,
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        svc = client.get_service("AdGroupCriterionService")
        ga = client.get_service("GoogleAdsService")

        op = client.get_type("AdGroupCriterionOperation")
        crit = op.create
        crit.ad_group = ga.ad_group_path(customer_id, ad_group_id)
        crit._pb.audience.audience = audience_resource_name

        rn = svc.mutate_ad_group_criteria(customer_id=customer_id, operations=[op]).results[0].resource_name
        return {"success": True, "resource_name": rn}
    except GoogleAdsException as ex:
        errors = [e.message for e in ex.failure.errors]
        logger.error("attach_audience_to_demand_gen_ad_group GoogleAdsException: %s", errors)
        return {"error": "; ".join(errors)}
    except Exception as e:
        logger.error("attach_audience_to_demand_gen_ad_group error: %s", e)
        return {"error": _friendly_ga_error(e)}


async def create_customer_audience(
    refresh_token: str,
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
    return await asyncio.to_thread(
        _sync_create_customer_audience,
        refresh_token, customer_id, name, description,
        gender_types, min_age, max_age, parental_statuses,
        household_incomes, user_list_ids,
        login_customer_id,
    )


async def attach_audience_to_demand_gen_ad_group(
    refresh_token: str,
    customer_id: str,
    ad_group_id: str,
    audience_resource_name: str,
    login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(
        _sync_attach_audience_to_demand_gen_ad_group,
        refresh_token, customer_id, ad_group_id, audience_resource_name,
        login_customer_id,
    )


async def update_campaign(
    refresh_token: str, customer_id: str, campaign_id: str,
    name: str = None, status: str = None, end_date: str = None,
    login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(_sync_update_campaign, refresh_token, customer_id, campaign_id, name, status, end_date, login_customer_id)

async def pause_campaign(refresh_token: str, customer_id: str, campaign_id: str, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_pause_campaign, refresh_token, customer_id, campaign_id, login_customer_id)

async def enable_campaign(refresh_token: str, customer_id: str, campaign_id: str, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_enable_campaign, refresh_token, customer_id, campaign_id, login_customer_id)

async def remove_campaign(refresh_token: str, customer_id: str, campaign_id: str, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_remove_campaign, refresh_token, customer_id, campaign_id, login_customer_id)

async def update_campaign_budget(
    refresh_token: str, customer_id: str, campaign_budget_id: str, amount_micros: int,
    login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(_sync_update_campaign_budget, refresh_token, customer_id, campaign_budget_id, amount_micros, login_customer_id)

async def get_ad_groups(refresh_token: str, customer_id: str, campaign_id: str = None, name_filter: str = None, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_get_ad_groups, refresh_token, customer_id, campaign_id, name_filter, login_customer_id)

async def get_ad_group(refresh_token: str, customer_id: str, ad_group_id: str, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_get_ad_group, refresh_token, customer_id, ad_group_id, login_customer_id)

async def get_asset_groups(refresh_token: str, customer_id: str, campaign_id: str = None, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_get_asset_groups, refresh_token, customer_id, campaign_id, login_customer_id)

async def create_ad_group(
    refresh_token: str, customer_id: str, campaign_id: str, name: str,
    ad_group_type: str,
    cpc_bid_micros: int = None, status: str = "PAUSED",
    channel_strategy: str = None,
    selected_channels: list = None,
    optimized_targeting_enabled: bool = None,
    exclude_demographic_expansion: bool = None,
    target_cpa_micros: int = None,
    target_roas: float = None,
    login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(
        _sync_create_ad_group, refresh_token, customer_id, campaign_id, name,
        ad_group_type, cpc_bid_micros, status, channel_strategy,
        selected_channels, optimized_targeting_enabled,
        exclude_demographic_expansion, target_cpa_micros, target_roas,
        login_customer_id,
    )

async def update_ad_group(
    refresh_token: str, customer_id: str, ad_group_id: str,
    name: str = None, status: str = None, cpc_bid_micros: int = None,
    login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(_sync_update_ad_group, refresh_token, customer_id, ad_group_id, name, status, cpc_bid_micros, login_customer_id)

async def pause_ad_group(refresh_token: str, customer_id: str, ad_group_id: str, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_pause_ad_group, refresh_token, customer_id, ad_group_id, login_customer_id)

async def enable_ad_group(refresh_token: str, customer_id: str, ad_group_id: str, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_enable_ad_group, refresh_token, customer_id, ad_group_id, login_customer_id)

async def remove_ad_group(refresh_token: str, customer_id: str, ad_group_id: str, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_remove_ad_group, refresh_token, customer_id, ad_group_id, login_customer_id)

async def list_ads(refresh_token: str, customer_id: str, ad_group_id: str = None, name_filter: str = None, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_list_ads, refresh_token, customer_id, ad_group_id, name_filter, login_customer_id)

async def get_ad(refresh_token: str, customer_id: str, ad_group_id: str, ad_id: str, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_get_ad, refresh_token, customer_id, ad_group_id, ad_id, login_customer_id)

async def create_responsive_search_ad(
    refresh_token: str, customer_id: str, ad_group_id: str,
    headlines: list, descriptions: list, final_url: str,
    login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(
        _sync_create_responsive_search_ad, refresh_token, customer_id, ad_group_id, headlines, descriptions, final_url,
        login_customer_id,
    )

async def create_responsive_display_ad(
    refresh_token: str, customer_id: str, ad_group_id: str,
    headlines: list, long_headline: str, descriptions: list,
    business_name: str, final_url: str,
    marketing_image_resource_names: list,
    logo_image_resource_names: list = None,
    square_image_resource_names: list = None,
    square_logo_image_resource_names: list = None,
    login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(
        _sync_create_responsive_display_ad,
        refresh_token, customer_id, ad_group_id,
        headlines, long_headline, descriptions,
        business_name, final_url,
        marketing_image_resource_names, logo_image_resource_names,
        square_image_resource_names, square_logo_image_resource_names,
        login_customer_id,
    )

async def create_demand_gen_multi_asset_ad(
    refresh_token: str, customer_id: str, ad_group_id: str,
    business_name: str, final_url: str,
    headlines: list, descriptions: list,
    marketing_image_resource_names: list,
    square_image_resource_names: list,
    logo_image_resource_names: list,
    youtube_video_resource_names: list = None,
    call_to_action: str = None,
    login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(
        _sync_create_demand_gen_multi_asset_ad,
        refresh_token, customer_id, ad_group_id,
        business_name, final_url,
        headlines, descriptions,
        marketing_image_resource_names, square_image_resource_names,
        logo_image_resource_names, youtube_video_resource_names,
        call_to_action,
        login_customer_id,
    )

async def create_demand_gen_carousel_ad(
    refresh_token: str, customer_id: str, ad_group_id: str,
    business_name: str, headline: str, description: str, final_url: str,
    logo_image_resource_name: str, carousel_cards: list,
    call_to_action: str = None,
    login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(
        _sync_create_demand_gen_carousel_ad,
        refresh_token, customer_id, ad_group_id,
        business_name, headline, description, final_url, logo_image_resource_name, carousel_cards,
        call_to_action,
        login_customer_id,
    )

async def create_demand_gen_video_responsive_ad(
    refresh_token: str, customer_id: str, ad_group_id: str,
    business_name: str, final_url: str,
    headlines: list, long_headlines: list, descriptions: list,
    youtube_video_resource_names: list,
    logo_image_resource_names: list,
    breadcrumb1: str = None, breadcrumb2: str = None,
    ad_name: str = None,
    call_to_action: str = None,
    login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(
        _sync_create_demand_gen_video_responsive_ad,
        refresh_token, customer_id, ad_group_id,
        business_name, final_url,
        headlines, long_headlines, descriptions,
        youtube_video_resource_names, logo_image_resource_names,
        breadcrumb1, breadcrumb2, ad_name, call_to_action,
        login_customer_id,
    )

async def update_ad(
    refresh_token: str, customer_id: str, ad_group_id: str, ad_id: str,
    ad_type: str = "rsa",
    headlines: list = None, descriptions: list = None, final_url: str = None,
    phone_number: str = None,
    marketing_image_resource_names: list = None,
    logo_image_resource_names: list = None,
    login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(
        _sync_update_ad,
        refresh_token, customer_id, ad_group_id, ad_id,
        ad_type, headlines, descriptions, final_url,
        phone_number, marketing_image_resource_names, logo_image_resource_names,
        login_customer_id,
    )

async def pause_ad(refresh_token: str, customer_id: str, ad_group_id: str, ad_id: str, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_update_ad_status, refresh_token, customer_id, ad_group_id, ad_id, "PAUSED", login_customer_id)

async def enable_ad(refresh_token: str, customer_id: str, ad_group_id: str, ad_id: str, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_update_ad_status, refresh_token, customer_id, ad_group_id, ad_id, "ENABLED", login_customer_id)

async def remove_ad(refresh_token: str, customer_id: str, ad_group_id: str, ad_id: str, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_remove_ad, refresh_token, customer_id, ad_group_id, ad_id, login_customer_id)

async def list_assets(refresh_token: str, customer_id: str, asset_type: str = None, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_list_assets, refresh_token, customer_id, asset_type, login_customer_id)

async def list_keywords(refresh_token: str, customer_id: str, ad_group_id: str = None, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_list_keywords, refresh_token, customer_id, ad_group_id, login_customer_id)

async def add_keyword(
    refresh_token: str, customer_id: str, ad_group_id: str,
    keywords: list, match_type: str = "BROAD",
    cpc_bid_micros: int = None, status: str = "ENABLED",
    login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(
        _sync_add_keywords, refresh_token, customer_id, ad_group_id, keywords, match_type, cpc_bid_micros, status,
        login_customer_id,
    )

async def pause_keyword(refresh_token: str, customer_id: str, ad_group_id: str, criterion_id: str, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_update_keyword_status, refresh_token, customer_id, ad_group_id, criterion_id, "PAUSED", login_customer_id)

async def enable_keyword(refresh_token: str, customer_id: str, ad_group_id: str, criterion_id: str, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_update_keyword_status, refresh_token, customer_id, ad_group_id, criterion_id, "ENABLED", login_customer_id)

async def remove_keyword(refresh_token: str, customer_id: str, ad_group_id: str, criterion_id: str, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_remove_keyword, refresh_token, customer_id, ad_group_id, criterion_id, login_customer_id)

async def set_keyword_bid(
    refresh_token: str, customer_id: str, ad_group_id: str, criterion_id: str, cpc_bid_micros: int,
    login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(_sync_set_keyword_bid, refresh_token, customer_id, ad_group_id, criterion_id, cpc_bid_micros, login_customer_id)

async def set_ad_group_bid(refresh_token: str, customer_id: str, ad_group_id: str, cpc_bid_micros: int, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_set_ad_group_bid, refresh_token, customer_id, ad_group_id, cpc_bid_micros, login_customer_id)

async def list_negative_keywords(
    refresh_token: str, customer_id: str, campaign_id: str = None, ad_group_id: str = None,
    login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(_sync_list_negative_keywords, refresh_token, customer_id, campaign_id, ad_group_id, login_customer_id)

async def add_negative_keyword(
    refresh_token: str, customer_id: str, keyword_text: str,
    match_type: str = "BROAD", campaign_id: str = None, ad_group_id: str = None,
    login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(
        _sync_add_negative_keyword, refresh_token, customer_id, keyword_text, match_type, campaign_id, ad_group_id,
        login_customer_id,
    )

async def list_location_targets(refresh_token: str, customer_id: str, campaign_id: str, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_list_location_targets, refresh_token, customer_id, campaign_id, login_customer_id)

async def add_location_targeting(
    refresh_token: str, customer_id: str, campaign_id: str,
    geo_target_constant_id: str, negative: bool = False,
    login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(
        _sync_add_location_targeting, refresh_token, customer_id, campaign_id, geo_target_constant_id, negative,
        login_customer_id,
    )

async def resolve_geo_targets(refresh_token: str, customer_id: str, names: list) -> dict:
    return await asyncio.to_thread(_sync_resolve_geo_targets, refresh_token, customer_id, names)

async def resolve_languages(refresh_token: str, customer_id: str, names: list, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_resolve_languages, refresh_token, customer_id, names, login_customer_id)

async def list_audiences(refresh_token: str, customer_id: str, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_list_audiences, refresh_token, customer_id, login_customer_id)

async def add_audience_targeting(
    refresh_token: str, customer_id: str, ad_group_id: str, user_list_id: str,
    login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(_sync_add_audience_targeting, refresh_token, customer_id, ad_group_id, user_list_id, login_customer_id)

async def list_language_constants(refresh_token: str, customer_id: str, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_list_language_constants, refresh_token, customer_id, login_customer_id)

async def add_language_targeting(
    refresh_token: str, customer_id: str, campaign_id: str, language_ids: list,
    login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(_sync_add_language_targeting, refresh_token, customer_id, campaign_id, language_ids, login_customer_id)

async def add_gender_targeting(
    refresh_token: str, customer_id: str, ad_group_id: str,
    genders: list, negative: bool = False, bid_modifier: float = None,
    login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(_sync_add_gender_targeting, refresh_token, customer_id, ad_group_id, genders, negative, bid_modifier, login_customer_id)

async def add_age_range_targeting(
    refresh_token: str, customer_id: str, ad_group_id: str,
    age_ranges: list, negative: bool = False, bid_modifier: float = None,
    login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(_sync_add_age_range_targeting, refresh_token, customer_id, ad_group_id, age_ranges, negative, bid_modifier, login_customer_id)

async def add_parental_status_targeting(
    refresh_token: str, customer_id: str, ad_group_id: str,
    parental_statuses: list, negative: bool = False, bid_modifier: float = None,
    login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(
        _sync_add_parental_status_targeting, refresh_token, customer_id,
        ad_group_id, parental_statuses, negative, bid_modifier, login_customer_id,
    )

async def add_household_income_targeting(
    refresh_token: str, customer_id: str, ad_group_id: str,
    income_ranges: list, negative: bool = False, bid_modifier: float = None,
    login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(
        _sync_add_household_income_targeting, refresh_token, customer_id,
        ad_group_id, income_ranges, negative, bid_modifier, login_customer_id,
    )

async def link_asset_to_campaign(
    refresh_token: str, customer_id: str, campaign_id: str,
    asset_resource_name: str, field_type: str,
    login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(_sync_link_asset_to_campaign, refresh_token, customer_id, campaign_id, asset_resource_name, field_type, login_customer_id)

async def set_campaign_conversion_goal(
    refresh_token: str, customer_id: str, campaign_id: str,
    goal_category: str, biddable: bool = True, goal_origin: str = "WEBSITE",
    login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(_sync_set_campaign_conversion_goal, refresh_token, customer_id, campaign_id, goal_category, biddable, goal_origin, login_customer_id)

async def get_campaign_performance(refresh_token: str, customer_id: str, date_range: str) -> dict:
    return await asyncio.to_thread(_sync_get_campaign_performance, refresh_token, customer_id, date_range)

async def get_ad_group_performance(
    refresh_token: str, customer_id: str, date_range: str, campaign_id: str = None
) -> dict:
    return await asyncio.to_thread(_sync_get_ad_group_performance, refresh_token, customer_id, date_range, campaign_id)

async def get_ad_performance(
    refresh_token: str, customer_id: str, date_range: str, ad_group_id: str = None
) -> dict:
    return await asyncio.to_thread(_sync_get_ad_performance, refresh_token, customer_id, date_range, ad_group_id)

async def get_keyword_performance(
    refresh_token: str, customer_id: str, date_range: str, ad_group_id: str = None
) -> dict:
    return await asyncio.to_thread(_sync_get_keyword_performance, refresh_token, customer_id, date_range, ad_group_id)

async def get_performance_by_device(
    refresh_token: str, customer_id: str, date_range: str, campaign_id: str = None
) -> dict:
    return await asyncio.to_thread(_sync_get_performance_by_device, refresh_token, customer_id, date_range, campaign_id)

async def get_performance_by_date(
    refresh_token: str, customer_id: str, date_range: str, campaign_id: str = None
) -> dict:
    return await asyncio.to_thread(_sync_get_performance_by_date, refresh_token, customer_id, date_range, campaign_id)

async def get_performance_by_location(
    refresh_token: str, customer_id: str, date_range: str, campaign_id: str = None
) -> dict:
    return await asyncio.to_thread(_sync_get_performance_by_location, refresh_token, customer_id, date_range, campaign_id)

async def get_search_terms_report(
    refresh_token: str, customer_id: str, date_range: str, campaign_id: str = None,
    login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(_sync_get_search_terms_report, refresh_token, customer_id, date_range, campaign_id, login_customer_id)


# ---------------------------------------------------------------------------
# Unified insights — ONE GAQL builder for every level + segment breakdown.
# Mirrors meta_get_insights. Level/segment/dim maps + the metric list live in
# constants.py (GA_METRICS is the single place to add/remove metrics).
# ---------------------------------------------------------------------------

# SELECT clause for metrics, derived once from GA_METRICS (dedup, keep order).
_GA_METRIC_SELECT = ", ".join(dict.fromkeys(g for g, _ in GA_METRICS.values()))
# Asset-group level selects only the additive bases (see GA_ASSET_GROUP_METRICS).
_GA_ASSET_GROUP_METRIC_SELECT = ", ".join(
    dict.fromkeys(GA_METRICS[n][0] for n in GA_ASSET_GROUP_METRICS)
)


def _ga_dims(level: str, row) -> dict:
    # `account_id` is included at EVERY level (not just "account") so a row
    # is self-describing about which account it belongs to, even after
    # several accounts' rows get merged into one bulk/fan-out result — see
    # GA_DIM_SELECT's comment for the incident this fixes.
    if level == "account":
        return {"account_id": str(row.customer.id), "account_name": row.customer.descriptive_name}
    if level == "campaign":
        return {"account_id": str(row.customer.id),
                "campaign_id": str(row.campaign.id), "campaign_name": row.campaign.name}
    if level == "ad_group":
        return {"account_id": str(row.customer.id),
                "ad_group_id": str(row.ad_group.id), "ad_group_name": row.ad_group.name,
                "campaign_id": str(row.campaign.id), "campaign_name": row.campaign.name}
    if level == "asset_group":
        return {"account_id": str(row.customer.id),
                "asset_group_id": str(row.asset_group.id), "asset_group_name": row.asset_group.name,
                "status": row.asset_group.status.name,
                "campaign_id": str(row.campaign.id), "campaign_name": row.campaign.name}
    if level == "ad":
        return {"account_id": str(row.customer.id),
                "ad_id": str(row.ad_group_ad.ad.id), "ad_name": row.ad_group_ad.ad.name,
                "ad_group_id": str(row.ad_group.id), "ad_group_name": row.ad_group.name,
                "campaign_id": str(row.campaign.id), "campaign_name": row.campaign.name}
    if level == "keyword":
        return {"account_id": str(row.customer.id),
                "criterion_id": str(row.ad_group_criterion.criterion_id),
                "keyword_text": row.ad_group_criterion.keyword.text,
                "ad_group_id": str(row.ad_group.id), "ad_group_name": row.ad_group.name,
                "campaign_id": str(row.campaign.id), "campaign_name": row.campaign.name}
    return {}


def _extract_row_value(row, field_path: str):
    """Generic GAQL-field → Python value. Walks the dotted field path on the proto
    row; enum leaves return their .name, scalars return raw. Handles proto-plus
    reserved-word attrs (GAQL 'type' is exposed as 'type_'). Returns None if any
    segment of the path is missing."""
    obj = row
    for part in field_path.split("."):
        if hasattr(obj, part):
            obj = getattr(obj, part)
        elif hasattr(obj, part + "_"):      # 'type' → 'type_', etc.
            obj = getattr(obj, part + "_")
        else:
            return None
        if obj is None:
            return None
    return getattr(obj, "name", obj)        # enum → name; scalar → itself


def _ga_segment(breakdown: str, row) -> dict:
    # Special-cased for stable output keys / downstream enrichment hooks.
    if breakdown == "age":
        return {"age_range": row.ad_group_criterion.age_range.type_.name}
    if breakdown == "location":
        return {"country_criterion_id": str(row.geographic_view.country_criterion_id)}
    # Every other resource breakdown (gender / income_range / parental_status).
    if breakdown in GA_RESOURCE_BREAKDOWN:
        _, field = GA_RESOURCE_BREAKDOWN[breakdown]
        return {breakdown: _extract_row_value(row, field)}
    # Any segments.* breakdown — output key is the breakdown name itself.
    field = GA_SEGMENT_SELECT.get(breakdown)
    if field:
        return {breakdown: _extract_row_value(row, field)}
    return {}


def _ga_location_names(ga, customer_id: str, ids) -> dict:
    """Map geo target constant ids → readable names (e.g. 2356 → 'India'),
    so a location breakdown can show names instead of raw criterion ids."""
    ids = [str(i) for i in ids if str(i).strip()]
    if not ids:
        return {}
    query = (
        "SELECT geo_target_constant.id, geo_target_constant.name "
        f"FROM geo_target_constant WHERE geo_target_constant.id IN ({', '.join(ids)})"
    )
    out = {}
    try:
        for row in ga.search(customer_id=customer_id, query=query):
            out[str(row.geo_target_constant.id)] = row.geo_target_constant.name
    except Exception as e:
        logger.warning("geo_target_constant lookup failed: %s", e)
    return out


def _ga_metrics(row, names=None) -> dict:
    """Read each metric in GA_METRICS off the row, applying its transform; then
    derive ROAS from cost + conversions_value when both are present.

    `names` limits it to the metrics the query actually SELECTed (asset-group
    level): the rest are omitted, not read as the proto's default 0."""
    out = {}
    for name, (gaql_field, transform) in GA_METRICS.items():
        if names is not None and name not in names:
            continue
        val = getattr(row.metrics, gaql_field.split(".", 1)[1])  # "metrics.x" -> row.metrics.x
        if transform == "micros":
            val = round(val / 1_000_000, 2)
        elif transform == "pct":
            val = round(val * 100, 2)
        elif transform == "round2":
            val = round(val, 2)
        out[name] = val
    if "cost" in out and "conversions_value" in out:
        out["roas"] = round(out["conversions_value"] / out["cost"], 2) if out["cost"] else 0
    return out


def _ga_is_metrics(row) -> dict:
    """Search impression-share ratios as percentages, or None where Google
    reports none (a campaign that serves no Search traffic) — never a fake 0."""
    out = {}
    for name, field in GA_CAMPAIGN_IS_METRICS.items():
        attr = field.split(".", 1)[1]
        try:
            present = row.metrics._pb.HasField(attr)
        except Exception:                                  # noqa: BLE001
            present = True
        val = getattr(row.metrics, attr, None) if present else None
        out[name] = round(float(val) * 100, 2) if val is not None else None
    return out


def _aggregate_rows(rows: list[dict]) -> list[dict]:
    """Collapse rows by their non-metric (id/segment) fields, summing additive
    metrics and recomputing ratios. GAQL does NOT aggregate the demographic views
    (age_range_view/gender_view) across ad groups — they're criterion-grained — so
    account/campaign-level age|gender must be summed here (e.g. ~600 ad-group
    criteria × 3 genders → 3 rows)."""
    agg: dict = {}
    for r in rows:
        dims = {k: v for k, v in r.items() if k in GA_ID_FIELDS}
        key = tuple(sorted(dims.items()))
        a = agg.setdefault(key, dict(dims))
        for m in GA_ADDITIVE_METRICS:
            if m in r:
                a[m] = a.get(m, 0) + (r.get(m) or 0)
    out = []
    for a in agg.values():
        imp = a.get("impressions", 0) or 0
        clk = a.get("clicks", 0) or 0
        cost = a.get("cost", 0) or 0
        cv = a.get("conversions_value", 0) or 0
        if "cost" in a:
            a["cost"] = round(cost, 2)
        if "conversions" in a:
            a["conversions"] = round(a.get("conversions", 0) or 0, 2)
        if "conversions_value" in a:
            a["conversions_value"] = round(cv, 2)
        conv = a.get("conversions", 0) or 0
        a["ctr_pct"] = round(clk / imp * 100, 2) if imp else 0
        a["avg_cpc"] = round(cost / clk, 2) if clk else 0
        a["avg_cpm"] = round(cost / imp * 1000, 2) if imp else 0
        a["roas"] = round(cv / cost, 2) if cost else 0
        # Recompute the funnel-efficiency ratios from the summed additive metrics
        # (they can't be summed directly across criterion rows).
        a["cost_per_conversion"] = round(cost / conv, 2) if conv else 0
        # Google's own definition: conversions ÷ INTERACTIONS (not clicks).
        inter = a.get("interactions")
        if inter is not None:
            a["conversion_rate_pct"] = round(conv / inter * 100, 2) if inter else 0
        else:
            a["conversion_rate_pct"] = round(conv / clk * 100, 2) if clk else 0
        out.append(a)
    out.sort(key=lambda x: x.get("cost", 0), reverse=True)
    return out


_GA_RANGE_RE = re.compile(r"^\s*(\d{4}-\d{2}-\d{2})\s*(?:to|\.\.|,)\s*(\d{4}-\d{2}-\d{2})\s*$")
_GA_ROLLING_RE = re.compile(r"^\s*LAST_(\d+)_DAYS\s*$", re.IGNORECASE)


def _ga_normalize_date_range(date_range: str) -> str:
    """Turn a rolling 'LAST_N_DAYS' that Google has NO native preset for (e.g.
    LAST_90_DAYS, LAST_60_DAYS) into an explicit 'YYYY-MM-DD to YYYY-MM-DD' window
    ending YESTERDAY (Google's LAST_N excludes today) — mirroring what
    get_performance_comparison already does. Native presets in GA_DATE_RANGES and
    explicit ranges pass through unchanged, so callers can pass LAST_90_DAYS and it
    just works instead of erroring."""
    dr = (date_range or "").strip()
    if dr.upper() in GA_DATE_RANGES or _GA_RANGE_RE.match(dr):
        return dr  # already a native preset or explicit range — leave it
    m = _GA_ROLLING_RE.match(dr)
    if m and int(m.group(1)) > 0:
        n = int(m.group(1))
        until = date.today() - timedelta(days=1)
        since = until - timedelta(days=n - 1)
        return f"{since} to {until}"
    return dr


def _ga_date_valid(date_range: str) -> bool:
    """True if date_range is a supported preset OR a 'YYYY-MM-DD to YYYY-MM-DD' range.
    Google only ships 7/14/30/90-day presets — arbitrary 'LAST_N_DAYS' is rejected so
    the caller passes an explicit date range instead of an invalid DURING literal."""
    dr = (date_range or "").strip()
    return dr.upper() in GA_DATE_RANGES or bool(_GA_RANGE_RE.match(dr))


def _ga_date_clause(date_range: str) -> str:
    """GAQL WHERE fragment for a date window. Accepts a preset (→ 'DURING PRESET')
    or an explicit 'YYYY-MM-DD to YYYY-MM-DD' range (→ 'BETWEEN ... AND ...')."""
    m = _GA_RANGE_RE.match(date_range or "")
    if m:
        return f"segments.date BETWEEN '{m.group(1)}' AND '{m.group(2)}'"
    return f"segments.date DURING {date_range}"


def _ga_id_clause(field: str, value) -> str | None:
    """GAQL clause for an id filter — '= X' for a single id, 'IN (...)' for a list."""
    if value is None or value == "":
        return None
    if isinstance(value, (list, tuple)):
        vals = [str(v) for v in value if str(v).strip()]
        return f"{field} IN ({', '.join(vals)})" if vals else None
    return f"{field} = {value}"


def _sync_get_insights(
    refresh_token: str, customer_id: str, level: str, date_range: str,
    breakdown: str = None, campaign_id=None, ad_group_id=None, ad_id=None, keyword_id=None,
    aggregate: bool = False, login_customer_id: str = None,
) -> dict:
    """Build + run ONE GAQL query for a level + optional breakdown. Each id
    filter accepts a single id (→ '=') OR a list (→ 'IN (...)'), so the same
    builder serves single-entity drill-downs AND the bulk tools.

    aggregate=True collapses the per-entity rows into ONE combined result — sums
    the additive metrics and recomputes the ratios (GAQL can't aggregate across
    entities in one query). Entity dims are stripped so everything merges; any
    breakdown dim is kept, so a breakdown aggregates per segment."""
    level = (level or "campaign").lower()
    if level not in GA_LEVEL_RESOURCE:
        return {"error": f"Invalid level '{level}' — use account | campaign | ad_group | ad | keyword"}
    # No date_range at all → NO date filter in the query. GAQL then returns the
    # entity's natural all-time totals (its active period, as one aggregate row
    # per entity) — which is the time-scope policy's default (2026-07-23):
    # explicit user range > conversation range > no filter. A silent 30-day
    # window is never substituted here.
    dr_upper = (date_range or "").strip().upper()
    if not dr_upper or dr_upper in ("LIFETIME", "ALL_TIME", "ALLTIME", "MAX", "MAXIMUM", "ALL TIME", "ALL-TIME", "LIFETIME_PERIOD"):
        date_range = None
    # Google has no LAST_90_DAYS (etc.) preset — convert any such rolling window to
    # an explicit date range up front so the caller can pass it and it just works.
    if date_range is not None:
        date_range = _ga_normalize_date_range(date_range)
    if date_range is not None and not _ga_date_valid(date_range):
        return {"error": (
            f"Unsupported date_range '{date_range}'. Use a preset "
            f"({' | '.join(sorted(GA_DATE_RANGES))}) or an explicit 'YYYY-MM-DD to YYYY-MM-DD' range "
            "(Google has no LAST_5_DAYS etc. — pass a date range for arbitrary windows)."
        )}
    # Accept both the short key ("device") and the full GAQL field ("segments.device").
    if breakdown:
        breakdown = breakdown.strip().lower()
        if breakdown.startswith("segments."):
            breakdown = breakdown.split(".", 1)[1]
    is_resource_bd = breakdown in GA_RESOURCE_BREAKDOWN
    if breakdown and breakdown not in GA_SEGMENT_SELECT and not is_resource_bd:
        return {"error": (
            f"Unsupported breakdown '{breakdown}'. Supported — "
            f"demographic/geo (own view, account/campaign/ad_group level only): "
            f"{', '.join(sorted(GA_RESOURCE_BREAKDOWN))}; "
            f"segment (segments.*): {', '.join(sorted(GA_SEGMENT_SELECT))}."
        )}
    if is_resource_bd and level not in GA_RESOURCE_DIM_SELECT:
        return {"error": (
            f"breakdown='{breakdown}' is only available at account / campaign / ad_group level "
            f"(not {level}) — it comes from an ad-group-grained view."
        )}
    try:
        # Pass customer_id (so a child account's parent MCC is auto-resolved into
        # login-customer-id) plus any explicit override — previously this built a
        # client with NO customer_id, so login-customer-id was never set and metrics
        # on an MCC child were rejected.
        client = _build_client(refresh_token, customer_id, login_customer_id)
        ga = client.get_service("GoogleAdsService")

        if is_resource_bd:
            from_resource, bd_field = GA_RESOURCE_BREAKDOWN[breakdown]
            dims = GA_RESOURCE_DIM_SELECT[level]
            select = ", ".join(p for p in (dims, bd_field, _GA_METRIC_SELECT) if p)
        else:
            from_resource = GA_LEVEL_RESOURCE[level]
            select = GA_DIM_SELECT[level]
            if breakdown:
                select += f", {GA_SEGMENT_SELECT[breakdown]}"
            select += f", {_GA_METRIC_SELECT if level != 'asset_group' else _GA_ASSET_GROUP_METRIC_SELECT}"
        # Impression share: plain campaign-level rows only (see constant).
        with_is = level == "campaign" and not breakdown and not is_resource_bd
        if with_is:
            select += ", " + ", ".join(GA_CAMPAIGN_IS_METRICS.values())
        # TrueView video views: plain entity-level rows only (see constant).
        with_video = (level in GA_VIDEO_LEVELS and not is_resource_bd
                      and breakdown in GA_VIDEO_BREAKDOWNS)
        if with_video:
            select += ", " + ", ".join(list(GA_VIDEO_METRICS.values()) + list(GA_VIDEO_QUARTILES.values()))

        where = [_ga_date_clause(date_range)] if date_range is not None else []
        # status filter only on standard resources (the demographic/geo views
        # have no straightforward status field).
        if level != "account" and not is_resource_bd:
            where.append(f"{GA_STATUS_FIELD[level]} != 'REMOVED'")
        # id filters — applied at the levels where the field exists.
        for field, value, applies in (
            ("campaign.id",                     campaign_id, level != "account"),
            ("ad_group.id",                     ad_group_id, level in ("ad_group", "ad", "keyword")),
            ("ad_group_ad.ad.id",               ad_id,       level == "ad" and not is_resource_bd),
            ("ad_group_criterion.criterion_id", keyword_id,  level == "keyword" and not is_resource_bd),
        ):
            if applies:
                clause = _ga_id_clause(field, value)
                if clause:
                    where.append(clause)

        # level=account with no date and no ids leaves `where` empty — a bare
        # "WHERE" is invalid GAQL ("unexpected end of query", 14zf25zm3gj).
        query = f"SELECT {select} FROM {from_resource}"
        if where:
            query += f" WHERE {' AND '.join(where)}"
        if level != "account":
            query += " ORDER BY metrics.cost_micros DESC"

        results = []
        truncated = False
        for row in ga.search(customer_id=customer_id, query=query):
            if len(results) >= GA_INSIGHTS_ROW_LIMIT:
                # STOP, DON'T SILENTLY KEEP GOING. `ga.search()` paginates
                # over gRPC with no cap of its own — without this an account
                # with more rows than the limit would stream every one of
                # them into memory with nothing to tell a caller the result
                # is complete. `truncated` below is the explicit signal; a
                # caller that ignores it is choosing to, not left unable to
                # know.
                truncated = True
                logger.warning(
                    "get_insights: row limit %d hit for customer=%s level=%s — "
                    "result is INCOMPLETE, truncated=True",
                    GA_INSIGHTS_ROW_LIMIT, customer_id, level,
                )
                break
            # account + resource breakdown selects no entity dims (views lack customer.*)
            r = {} if (is_resource_bd and level == "account") else _ga_dims(level, row)
            if breakdown:
                r.update(_ga_segment(breakdown, row))
            r.update(_ga_metrics(row, GA_ASSET_GROUP_METRICS if level == "asset_group" else None))
            if with_is:
                r.update(_ga_is_metrics(row))
            if with_video:
                for name, field in GA_VIDEO_METRICS.items():
                    r[name] = getattr(row.metrics, field.split(".", 1)[1])
                imps = row.metrics.impressions or 0
                for name, field in GA_VIDEO_QUARTILES.items():
                    rate = getattr(row.metrics, field.split(".", 1)[1]) or 0.0
                    r[name] = round(rate * imps)           # a count — adds up like views
            results.append(r)
        # DEBUG: resource breakdowns (gender/age/location) are criterion-grained and
        # NOT aggregated by GAQL — log row count + query so we can see the blow-up
        # (e.g. account-level age = ad_groups × age buckets, not ~7 rows).
        if is_resource_bd:
            raw_count = len(results)
            # GAQL returns these views criterion-grained — sum to the requested grain.
            results = _aggregate_rows(results)
            logger.info(
                "get_insights resource breakdown=%s level=%s → %d raw rows aggregated to %d | query: %s",
                breakdown, level, raw_count, len(results), " ".join(query.split()),
            )
        # REACH — Google's "unique users" (+ avg frequency per user) for the window as a
        # whole. Not additive and not selectable with segments.date, so: a separate
        # plain query per campaign / ad group, merged by id. Search campaigns report 0
        # (left out — blank, not 0). A refusal never costs the main numbers.
        if level in ("campaign", "ad_group") and not breakdown and results:
            key = "campaign_id" if level == "campaign" else "ad_group_id"
            try:
                q2 = (f"SELECT {GA_DIM_SELECT[level]}, metrics.unique_users, "
                      f"metrics.average_impression_frequency_per_user FROM {from_resource} "
                      f"WHERE {' AND '.join(where)}")
                reach = {}
                for row2 in ga.search(customer_id=customer_id, query=q2):
                    u = row2.metrics.unique_users
                    if u:
                        reach[str(_ga_dims(level, row2).get(key))] = (int(u), row2.metrics.average_impression_frequency_per_user)
                for r in results:
                    hit = reach.get(str(r.get(key)))
                    if hit:
                        r["reach"] = hit[0]
                        r["frequency"] = round(float(hit[1] or 0), 2) or None
            except Exception as exc:                       # noqa: BLE001
                logger.warning("get_insights: unique_users unavailable for customer=%s level=%s: %s",
                               customer_id, level, exc)
            # Ad-group fallback: Google often reports no unique users per ad group
            # (Demand Gen, video) while the campaign has them. When an ad group is
            # the only one in its campaign that delivered, the campaign's unique users
            # ARE that ad group's — use them. Never for a campaign with several.
            if level == "ad_group":
                serving: dict[str, list] = {}
                for r in results:
                    if (r.get("impressions") or 0) > 0:
                        serving.setdefault(str(r.get("campaign_id")), []).append(r)
                need = {c: rs[0] for c, rs in serving.items() if len(rs) == 1 and not rs[0].get("reach")}
                if need:
                    try:
                        cw = [w for w in where if not w.startswith("ad_group.") and not w.startswith(GA_STATUS_FIELD["ad_group"])]
                        cw.append(_ga_id_clause("campaign.id", list(need)))
                        q3 = ("SELECT campaign.id, metrics.unique_users, metrics.average_impression_frequency_per_user "
                              f"FROM campaign WHERE {' AND '.join(w for w in cw if w)}")
                        for row3 in ga.search(customer_id=customer_id, query=q3):
                            r = need.get(str(row3.campaign.id))
                            if r is not None and row3.metrics.unique_users:
                                r["reach"] = int(row3.metrics.unique_users)
                                r["frequency"] = round(float(row3.metrics.average_impression_frequency_per_user or 0), 2) or None
                    except Exception as exc:               # noqa: BLE001
                        logger.warning("get_insights: campaign unique_users fallback failed for customer=%s: %s",
                                       customer_id, exc)
        # Enrich location rows with readable country names (2356 → "India").
        if breakdown == "location" and results:
            names = _ga_location_names(
                ga, customer_id, {r.get("country_criterion_id") for r in results}
            )
            for r in results:
                name = names.get(r.get("country_criterion_id"))
                if name:
                    r["location_name"] = name
        # Combine the selected entities into one result: drop entity dims so rows
        # merge, then sum + recompute ratios. A breakdown dim (age/device/…) is
        # kept, so the aggregation stays per-segment.
        if aggregate and results:
            if truncated:
                # An aggregate SUM over a truncated row set is not an
                # incomplete-but-honest result the way a plain row list would
                # be — it is a WRONG total, silently short by however many
                # rows were cut. That is worse than refusing to answer.
                return {"error": (
                    f"Cannot aggregate — more than {GA_INSIGHTS_ROW_LIMIT} rows matched "
                    "this selection and the combined total would be understated. "
                    "Narrow the date range or the selection and try again."
                )}
            stripped = [{k: v for k, v in r.items() if k not in GA_ENTITY_DIMS} for r in results]
            results = _aggregate_rows(stripped)
        return {
            "performance": results, "level": level, "breakdown": breakdown,
            "date_range": date_range, "truncated": truncated,
        }
    except Exception as e:
        logger.error("get_insights error (level=%s breakdown=%s): %s", level, breakdown, e)
        return {"error": _friendly_ga_error(e)}


#: EXTRA METRICS (Governance "+ Metric"). Caller-named GAQL metric fields,
#: validated here so nothing but a plain "metrics.<name>" can reach the query.
_GA_EXTRA_FIELD_RE = re.compile(r"^metrics\.[a-z0-9_]+$")
_GA_EXTRA_NAME_RE = re.compile(r"^[a-z0-9_]+$")
_GA_EXTRA_TRANSFORMS = {"raw", "pct", "micros", "round2"}


def _clean_extra_specs(extra_metrics) -> tuple[list[dict], str | None]:
    """[{name, field, transform}] validated, or an error naming the bad spec."""
    specs: list[dict] = []
    for spec in extra_metrics or []:
        if not isinstance(spec, dict):
            return [], "extra_metrics entries must be {name, field, transform} objects."
        name = str(spec.get("name") or "")
        field = str(spec.get("field") or "")
        transform = str(spec.get("transform") or "raw")
        if (not _GA_EXTRA_NAME_RE.match(name) or name in GA_ID_FIELDS
                or not _GA_EXTRA_FIELD_RE.match(field)
                or transform not in _GA_EXTRA_TRANSFORMS):
            return [], f"Invalid extra metric spec: {spec!r}."
        specs.append({"name": name, "field": field, "transform": transform})
    return specs, None


def _sync_extra_metrics(
    refresh_token: str, customer_id: str, level: str, date_range: str, specs: list[dict],
    campaign_id=None, ad_group_id=None, login_customer_id: str = None,
) -> dict:
    """ONE separate GAQL query for caller-chosen extra metrics, per entity.

    SEPARATE FROM THE MAIN QUERY ON PURPOSE: some metrics are not selectable on
    every resource / campaign type, and one incompatible field fails a whole
    GAQL query. Kept apart, a failure here can only cost the extras — the core
    comparison is never affected. Campaign / ad_group levels only, no segments.

    A metric Google does not report on a row is left OUT (never 0) so the
    caller can tell "zero" from "not reported".

    LOGGED LIKE ANY OTHER GA CALL (`_log_ga_call`): on failure this is the
    only place that can tell an auth/permission failure (GoogleAdsException
    on client build or search — error_code e.g. AUTHENTICATION_ERROR /
    AUTHORIZATION_ERROR), a GAQL/resource failure (error_code e.g.
    QUERY_ERROR / FIELD_ERROR — a field not valid for this resource/campaign
    type), or a quota failure (error_code e.g. QUOTA_ERROR /
    RESOURCE_EXHAUSTED) apart from one another — the caller only sees a
    flattened `{"error": "<sentence>"}`. Never catches: the exception still
    propagates exactly as before (to `get_performance_comparison`'s own
    `except Exception`), this only adds the missing diagnostic line first.
    """
    query = ""
    metric_names = [s["name"] for s in specs]
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        ga = client.get_service("GoogleAdsService")
        select = GA_DIM_SELECT[level] + ", " + ", ".join(s["field"] for s in specs)
        where = [_ga_date_clause(_ga_normalize_date_range(date_range)),
                 f"{GA_STATUS_FIELD[level]} != 'REMOVED'"]
        for field, value, applies in (
            ("campaign.id", campaign_id, True),
            ("ad_group.id", ad_group_id, level == "ad_group"),
        ):
            clause = _ga_id_clause(field, value) if applies else None
            if clause:
                where.append(clause)
        query = f"SELECT {select} FROM {GA_LEVEL_RESOURCE[level]} WHERE {' AND '.join(where)}"
        rows: list[dict] = []
        for row in ga.search(customer_id=customer_id, query=query):
            if len(rows) >= GA_INSIGHTS_ROW_LIMIT:
                logger.warning(
                    "extra_metrics: row limit %d hit for customer=%s level=%s metrics=%s — "
                    "extras refused as incomplete",
                    GA_INSIGHTS_ROW_LIMIT, customer_id, level, metric_names,
                )
                return {"error": f"extra metrics: more than {GA_INSIGHTS_ROW_LIMIT} rows"}
            r = _ga_dims(level, row)
            for s in specs:
                attr = s["field"].split(".", 1)[1]
                try:
                    present = row.metrics._pb.HasField(attr)
                except Exception:                                  # noqa: BLE001
                    present = True
                val = getattr(row.metrics, attr, None) if present else None
                if val is None:
                    continue
                v = float(val)
                if s["transform"] == "micros":
                    v = round(v / 1_000_000, 2)
                elif s["transform"] == "pct":
                    v = round(v * 100, 4)
                elif s["transform"] == "round2":
                    v = round(v, 2)
                r[s["name"]] = v
            rows.append(r)
    except Exception as exc:                                       # noqa: BLE001 — re-raised below
        _log_ga_call("extra_metrics", customer_id=customer_id, login_customer_id=login_customer_id,
                     query=query, level=level, metrics=metric_names, exc=exc)
        raise
    _log_ga_call("extra_metrics", customer_id=customer_id, login_customer_id=login_customer_id,
                 query=query, rows=len(rows), level=level, metrics=metric_names)
    return {"rows": rows}


async def get_insights(
    refresh_token: str, customer_id: str, level: str = "campaign", date_range: str = None,
    breakdown: str = None, campaign_id=None, ad_group_id=None, ad_id=None, keyword_id=None,
    aggregate: bool = False, login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(
        _sync_get_insights, refresh_token, customer_id, level, date_range,
        breakdown, campaign_id, ad_group_id, ad_id, keyword_id, aggregate, login_customer_id,
    )


# ================================================================
# LAYER 1 — SERVER-SIDE AGGREGATION (portfolio-scale)
# The LLM must never sort/aggregate raw campaign rows in-prompt. These tools do
# the ranking/rollup in GAQL + Python and return a COMPACT result, so a 500-campaign
# account comes back as ~10-40 rows, not 500. See docs/PORTFOLIO_SCALE_DESIGN.md.
# ================================================================

# Metrics we can ORDER BY directly in GAQL (real metric fields). "roas" is derived
# (conversions_value / cost) so it isn't GAQL-orderable — handled specially below.
GA_TOP_METRIC = {
    "cost":              "metrics.cost_micros",
    "conversions":       "metrics.conversions",
    "conversions_value": "metrics.conversions_value",
    "clicks":            "metrics.clicks",
    "impressions":       "metrics.impressions",
}


def _sync_get_top_campaigns(
    refresh_token: str, customer_id: str, date_range: str,
    metric: str = "cost", n: int = 10, min_spend: float = 0.0,
) -> dict:
    """Return the top-N campaigns by `metric`, ranked and capped SERVER-SIDE."""
    metric = (metric or "cost").lower()
    if metric != "roas" and metric not in GA_TOP_METRIC:
        return {"error": f"Unsupported metric '{metric}' — use "
                         f"{' | '.join(sorted(GA_TOP_METRIC))} | roas"}
    if not _ga_date_valid(date_range):
        return {"error": f"Unsupported date_range '{date_range}'."}
    n = max(1, min(int(n or 10), 100))
    try:
        client = _build_client(refresh_token)
        ga = client.get_service("GoogleAdsService")

        where = [_ga_date_clause(date_range), f"{GA_STATUS_FIELD['campaign']} != 'REMOVED'"]
        if min_spend and min_spend > 0:
            where.append(f"metrics.cost_micros > {int(min_spend * 1_000_000)}")

        select = f"{GA_DIM_SELECT['campaign']}, {_GA_METRIC_SELECT}"
        base = f"SELECT {select} FROM campaign WHERE {' AND '.join(where)}"

        if metric == "roas":
            # ROAS isn't GAQL-orderable; pull a bounded candidate set by conversions_value
            # (which correlates with revenue), then rank by computed ROAS in Python.
            query = base + f" ORDER BY metrics.conversions_value DESC LIMIT {max(n * 5, 50)}"
        else:
            query = base + f" ORDER BY {GA_TOP_METRIC[metric]} DESC LIMIT {n}"

        rows = []
        for row in ga.search(customer_id=customer_id, query=query):
            r = _ga_dims("campaign", row)
            r.update(_ga_metrics(row))
            rows.append(r)

        if metric == "roas":
            rows.sort(key=lambda r: r.get("roas", 0) or 0, reverse=True)
            rows = rows[:n]

        return {"top_campaigns": rows, "metric": metric, "n": n,
                "min_spend": min_spend, "date_range": date_range, "customer_id": customer_id}
    except Exception as e:
        logger.error("get_top_campaigns error (metric=%s): %s", metric, e)
        return {"error": str(e)}


async def get_top_campaigns(
    refresh_token: str, customer_id: str, date_range: str = "LAST_30_DAYS",
    metric: str = "cost", n: int = 10, min_spend: float = 0.0,
) -> dict:
    return await asyncio.to_thread(
        _sync_get_top_campaigns, refresh_token, customer_id, date_range, metric, n, min_spend,
    )


def _sync_get_account_rollup(
    refresh_token: str, customer_id: str, date_range: str, top_n: int = 5, min_spend: float = 0.0,
) -> dict:
    """One-account portfolio summary computed SERVER-SIDE: totals, blended ROAS,
    campaign count, and top/bottom-N — the compact unit the reduce step aggregates
    across accounts. Returns ~3*top_n rows + totals, never the full campaign list."""
    if not _ga_date_valid(date_range):
        return {"error": f"Unsupported date_range '{date_range}'."}
    top_n = max(1, min(int(top_n or 5), 50))
    try:
        client = _build_client(refresh_token)
        ga = client.get_service("GoogleAdsService")
        select = f"{GA_DIM_SELECT['campaign']}, {_GA_METRIC_SELECT}"
        query = (f"SELECT {select} FROM campaign "
                 f"WHERE {_ga_date_clause(date_range)} AND {GA_STATUS_FIELD['campaign']} != 'REMOVED' "
                 f"ORDER BY metrics.cost_micros DESC")

        rows = []
        for row in ga.search(customer_id=customer_id, query=query):
            r = _ga_dims("campaign", row)
            r.update(_ga_metrics(row))
            rows.append(r)

        totals = {k: 0.0 for k in ("cost", "conversions", "conversions_value", "clicks", "impressions")}
        for r in rows:
            for k in totals:
                totals[k] += r.get(k, 0) or 0
        totals = {k: round(v, 2) for k, v in totals.items()}
        blended_roas = round(totals["conversions_value"] / totals["cost"], 2) if totals["cost"] else 0

        # ROAS ranking ignores tiny-spend outliers (a 40x ROAS on ₹500 is noise).
        floor = max(min_spend, 0)
        rankable = [r for r in rows if (r.get("cost", 0) or 0) >= floor] or rows
        by_roas = sorted(rankable, key=lambda r: r.get("roas", 0) or 0, reverse=True)

        return {
            "customer_id": customer_id,
            "date_range": date_range,
            "campaign_count": len(rows),
            "totals": totals,
            "blended_roas": blended_roas,
            "top_by_spend": rows[:top_n],                 # rows already sorted by cost DESC
            "top_by_roas": by_roas[:top_n],
            "bottom_by_roas": list(reversed(by_roas[-top_n:])) if by_roas else [],
        }
    except Exception as e:
        logger.error("get_account_rollup error: %s", e)
        return {"error": str(e)}


async def get_account_rollup(
    refresh_token: str, customer_id: str, date_range: str = "LAST_30_DAYS",
    top_n: int = 5, min_spend: float = 0.0,
) -> dict:
    return await asyncio.to_thread(
        _sync_get_account_rollup, refresh_token, customer_id, date_range, top_n, min_spend,
    )


# M-5: change history — "what changed?" as evidence. Google's change_event resource
# only covers the last 30 days and requires a date filter + LIMIT.
_CHANGE_EVENT_MAX_LIMIT = 10_000
_CHANGE_DATE_RANGES = {"LAST_7_DAYS", "LAST_14_DAYS", "LAST_30_DAYS", "TODAY", "YESTERDAY"}


def _sync_get_change_history(
    refresh_token: str, customer_id: str, date_range: str = "LAST_14_DAYS", limit: int = 200,
) -> dict:
    dr = (date_range or "LAST_14_DAYS").upper()
    if dr not in _CHANGE_DATE_RANGES:
        return {"error": f"change history date_range must be one of {sorted(_CHANGE_DATE_RANGES)} "
                         "— Google limits change_event to the last 30 days."}
    # change_event REQUIRES a LIMIT (API max 10,000). Clamp to the API max, not a
    # lower guess, and flag `truncated` when it is hit so a clipped history is
    # never read as the complete one.
    limit = max(1, min(int(limit or 200), _CHANGE_EVENT_MAX_LIMIT))
    try:
        client = _build_client(refresh_token)
        ga = client.get_service("GoogleAdsService")
        query = (
            "SELECT change_event.change_date_time, change_event.change_resource_type, "
            "change_event.resource_change_operation, change_event.changed_fields, "
            "change_event.user_email, change_event.client_type "
            "FROM change_event "
            f"WHERE change_event.change_date_time DURING {dr} "
            "ORDER BY change_event.change_date_time DESC "
            f"LIMIT {limit}"
        )
        rows = []
        for row in ga.search(customer_id=customer_id, query=query):
            ce = row.change_event
            rows.append({
                "change_date_time": ce.change_date_time,
                "resource_type": ce.change_resource_type.name if ce.change_resource_type else None,
                "operation": ce.resource_change_operation.name if ce.resource_change_operation else None,
                "changed_fields": list(ce.changed_fields.paths) if getattr(ce, "changed_fields", None) else [],
                "user_email": ce.user_email,
                "client_type": ce.client_type.name if ce.client_type else None,
            })
        return {"changes": rows, "date_range": dr, "count": len(rows),
                "truncated": len(rows) >= limit}
    except Exception as e:
        logger.error("get_change_history error: %s", e)
        return {"error": str(e)}


async def get_change_history(
    refresh_token: str, customer_id: str, date_range: str = "LAST_14_DAYS", limit: int = 200,
) -> dict:
    return await asyncio.to_thread(
        _sync_get_change_history, refresh_token, customer_id, date_range, limit,
    )


async def get_impression_share(
    refresh_token: str, customer_id: str, level: str = "campaign",
    date_range: str = "LAST_30_DAYS", campaign_id: str = None,
) -> dict:
    return await asyncio.to_thread(
        _sync_get_impression_share, refresh_token, customer_id, level, date_range, campaign_id,
    )


async def get_quality_score(
    refresh_token: str, customer_id: str, date_range: str = "LAST_30_DAYS", ad_group_id: str = None,
) -> dict:
    return await asyncio.to_thread(
        _sync_get_quality_score, refresh_token, customer_id, date_range, ad_group_id,
    )


# ---------------------------------------------------------------------------
# Period-over-period comparison (Google Ads equivalent of Meta's
# get_insights_comparison). Supports entity levels AND breakdown levels.
# ---------------------------------------------------------------------------

def _ga_delta_pct(v1, v2) -> float | None:
    try:
        v1, v2 = float(v1), float(v2)
        if v2 == 0:
            return None
        return round((v1 - v2) / v2 * 100, 2)
    except (TypeError, ValueError):
        return None


async def get_performance_comparison(
    refresh_token: str,
    customer_id: str,
    period1: str,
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
    """Fetch two periods and return per-entity/segment delta comparison.

    The Google Ads equivalent of Meta's get_insights_comparison: period1 is the
    current period, period2 the baseline. Returns the same shape as Meta so the
    analyze layer treats both identically.

    period1 / period2 each accept a Google Ads preset (LAST_7_DAYS, THIS_MONTH, …)
    OR an explicit 'YYYY-MM-DD to YYYY-MM-DD' range. If period2 is OMITTED, the
    baseline is auto-derived as the equal-length window immediately BEFORE period1
    (so LAST_7_DAYS → the prior 7 days, THIS_MONTH → LAST_MONTH). A rolling period2
    of a DIFFERENT length than period1 (e.g. LAST_7_DAYS vs LAST_14_DAYS) is
    overridden — unequal/overlapping windows give meaningless deltas.

    Entity levels:    campaign | ad_group | asset_group (Performance Max) | ad | keyword
    Breakdown levels: device | date | day_of_week | hour | network | gender | age | location
                      (period-over-period deltas for a segment, analogous to Meta breakdowns)
    """
    level = (level or "campaign").lower()
    # Interface-parity with google_ads_get_insights: that tool takes the segment via
    # `breakdown` (+ level="campaign"), this one via `level`. Callers/planners reuse
    # the insights style and pass breakdown="network" here — so honor it: a breakdown
    # arg overrides level (campaign_id still scopes it). Without this, breakdown is
    # dropped and the comparison silently falls back to a campaign-level delta.
    if breakdown and str(breakdown).strip():
        level = str(breakdown).strip().lower()

    # Entity levels → get_insights(level=…); (key fields, display-name field) per level.
    _ENTITY = {
        "campaign": (("campaign_id",),  "campaign_name"),
        "ad_group": (("ad_group_id",),  "ad_group_name"),
        # Performance Max: asset groups (PMax campaigns have no ad groups).
        "asset_group": (("asset_group_id",), "asset_group_name"),
        "ad":       (("ad_id",),        "ad_name"),
        "keyword":  (("criterion_id",), "keyword_text"),
    }
    # Breakdown levels → get_insights(level=campaign, breakdown=…); value = the OUTPUT
    # KEY _ga_segment emits, used to match a segment's rows across the two periods.
    # Derived from the SAME breakdown catalog get_insights supports, so comparison and
    # insights stay in lockstep — every breakdown you can fetch, you can compare.
    # Segments and most resource views emit under the breakdown's own name; age and
    # location are the two whose output key differs (age_range / country_criterion_id).
    _BREAKDOWN_KEY = {bd: bd for bd in GA_SEGMENT_SELECT}
    _BREAKDOWN_KEY.update({bd: bd for bd in GA_RESOURCE_BREAKDOWN})
    _BREAKDOWN_KEY["age"] = "age_range"
    _BREAKDOWN_KEY["location"] = "country_criterion_id"

    if level in _ENTITY:
        key_fields, name_field = _ENTITY[level]
        # A list id (campaign_ids/ad_group_ids/ad_ids) → IN (...) filter at this level;
        # aggregate=True then sums the selected entities into ONE combined row per
        # period (delta of the selection as a unit). Falls back to the single-id
        # filters when no list is given.
        async def fetch(dr): return await get_insights(
            refresh_token, customer_id, level, dr,
            campaign_id=campaign_ids or campaign_id,
            ad_group_id=ad_group_ids or ad_group_id,
            ad_id=ad_ids,
            aggregate=aggregate,
            login_customer_id=login_customer_id,
        )
    elif level in _BREAKDOWN_KEY:
        seg = _BREAKDOWN_KEY[level]
        # Aggregate the breakdown at ACCOUNT level (group by the segment only) so
        # "gender" → ~3 rows, "age" → ~7 rows — not one row per campaign × segment.
        # If a campaign_id is given, scope to that one campaign instead.
        key_fields, name_field = (seg,), seg
        # Scope by the narrowest entity given, honoring the *_ids (plural) lists the
        # same way the entity branch does (`campaign_ids or campaign_id`). Without
        # this, an id-list selection (e.g. a report scoped via campaign_ids) is
        # silently ignored and the breakdown expands to EVERY campaign in the
        # account — the account-wide-vs-campaign discrepancy this fixes.
        scope_campaign = campaign_ids or campaign_id
        scope_ad_group = ad_group_ids or ad_group_id
        bd_level = "ad_group" if scope_ad_group else "campaign" if scope_campaign else "account"
        async def fetch(dr): return await get_insights(
            refresh_token, customer_id, bd_level, dr,
            breakdown=level, campaign_id=scope_campaign, ad_group_id=scope_ad_group,
            login_customer_id=login_customer_id,
        )
    else:
        return {"error": (
            f"Unsupported level '{level}' — entity: campaign | ad_group | ad | keyword; "
            f"breakdown (any get_insights breakdown): {', '.join(sorted(_BREAKDOWN_KEY))}"
        )}

    # ── Resolve the two windows (mirror of Meta's get_insights_comparison) ──
    # Equal-length, adjacent periods only — never a short window vs a longer one
    # that contains it (that makes spend/clicks look falsely down).
    _ROLLING_DAYS = {"LAST_7_DAYS": 7, "LAST_14_DAYS": 14, "LAST_30_DAYS": 30, "LAST_90_DAYS": 90}
    _CALENDAR_PRIOR = {"THIS_MONTH": "LAST_MONTH", "TODAY": "YESTERDAY"}

    def _as_range(spec):
        m = _GA_RANGE_RE.match(spec or "")
        return (m.group(1), m.group(2)) if m else None

    def _prior_range(since_s: str, until_s: str) -> str:
        s, u = date.fromisoformat(since_s), date.fromisoformat(until_s)
        length = (u - s).days + 1
        pu = s - timedelta(days=1)
        ps = pu - timedelta(days=length - 1)
        return f"{ps} to {pu}"

    p1_spec, p2_spec = period1, period2
    p1u, p2u = (period1 or "").upper(), (period2 or "").upper()

    # Guard: an explicit rolling period2 of a different length than a rolling
    # period1 (LAST_7_DAYS vs LAST_14_DAYS) is invalid → drop it and auto-derive.
    if p2_spec and p1u in _ROLLING_DAYS and p2u in _ROLLING_DAYS and _ROLLING_DAYS[p1u] != _ROLLING_DAYS[p2u]:
        logger.warning("comparison: overriding unequal rolling period2=%s for period1=%s", period2, period1)
        p2_spec = None

    if p2_spec is None:
        rng = _as_range(period1)
        if rng:
            p2_spec = _prior_range(rng[0], rng[1])
        elif p1u in _ROLLING_DAYS:
            n = _ROLLING_DAYS[p1u]
            cur_until = date.today() - timedelta(days=1)     # Google LAST_N excludes today
            cur_since = cur_until - timedelta(days=n - 1)
            p1_spec = f"{cur_since} to {cur_until}"           # pin to dates so both windows are adjacent
            p2_spec = _prior_range(str(cur_since), str(cur_until))
        elif p1u in _CALENDAR_PRIOR:
            p2_spec = _CALENDAR_PRIOR[p1u]
        else:
            return {"error": (
                f"Cannot auto-derive a baseline for period1='{period1}'. Google has no LAST_5_DAYS-style "
                "preset — for an arbitrary window pass period1 as an explicit 'YYYY-MM-DD to YYYY-MM-DD' "
                "range (the baseline is then derived as the prior equal-length window), or use a supported "
                "preset (LAST_7_DAYS / LAST_14_DAYS / LAST_30_DAYS / LAST_90_DAYS / THIS_MONTH / TODAY)."
            )}

    p1, p2 = await asyncio.gather(fetch(p1_spec), fetch(p2_spec))
    if p1.get("error"):
        return {"error": f"period1 ({p1_spec}) fetch failed: {p1['error']}"}
    if p2.get("error"):
        return {"error": f"period2 ({p2_spec}) fetch failed: {p2['error']}"}

    # EXTRA METRICS — a separate query per period, merged onto the core rows.
    # Plain campaign / ad_group comparisons only. A failure is REPORTED
    # (extra_metrics_error) and costs only the extras.
    extra_error = None
    if extra_metrics:
        specs, extra_error = _clean_extra_specs(extra_metrics)
        if not extra_error and (level not in ("campaign", "ad_group") or aggregate or breakdown):
            extra_error = "extra metrics are supported for plain campaign / ad_group comparisons only"
        if not extra_error and specs:
            try:
                x1, x2 = await asyncio.gather(*[
                    asyncio.to_thread(
                        _sync_extra_metrics, refresh_token, customer_id, level, spec, specs,
                        campaign_ids or campaign_id,
                        (ad_group_ids or ad_group_id) if level == "ad_group" else None,
                        login_customer_id,
                    )
                    for spec in (p1_spec, p2_spec)
                ])
            except Exception as exc:                          # noqa: BLE001
                x1 = x2 = {"error": _friendly_ga_error(exc)}
            extra_error = x1.get("error") or x2.get("error")
            if not extra_error:
                for core, extra in ((p1, x1), (p2, x2)):
                    by_key = {
                        "|".join(str(r.get(f, "")) for f in key_fields): r
                        for r in extra.get("rows") or []
                    }
                    for row in core.get("performance", []):
                        hit = by_key.get("|".join(str(row.get(f, "")) for f in key_fields))
                        if hit:
                            row.update({s["name"]: hit[s["name"]] for s in specs if s["name"] in hit})
        if extra_error:
            logger.warning("get_performance_comparison extra metrics failed: %s", extra_error)

    def _index(res: dict) -> dict:
        rows = res.get("performance", [])
        # Aggregated: ONE combined row with entity dims stripped → no entity key to
        # build, so index it under a constant so both periods match into one delta.
        if aggregate:
            return {"__selected__": rows[0]} if rows else {}
        out = {}
        for row in rows:
            key = "|".join(str(row.get(f, "")) for f in key_fields)
            if key.strip("|"):
                out[key] = row
        return out

    r1, r2 = _index(p1), _index(p2)
    entities = []
    for key in sorted(set(r1) | set(r2)):
        a, b = r1.get(key, {}), r2.get(key, {})
        name = ("Selected (combined)" if aggregate
                else a.get(name_field) or b.get(name_field) or key)
        metrics = {}
        for f in sorted({k for k in (set(a) | set(b)) if k not in GA_ID_FIELDS}):
            v1, v2 = a.get(f), b.get(f)
            if not isinstance(v1, (int, float)) and not isinstance(v2, (int, float)):
                continue
            d = _ga_delta_pct(v1, v2)
            metrics[f] = {
                "period1": v1,
                "period2": v2,
                "delta_pct": d,
                "direction": ("up" if d and d > 0 else "down" if d and d < 0 else "flat"),
            }

        # STABLE PROVIDER ID, NOT THE NAME. `key` is already the real
        # `key_fields` value (campaign.id / ad_group.id / ad.id / criterion_id)
        # for every ENTITY level — the join key and the entity's own
        # identity happen to be the same field. It was being computed and
        # then thrown away; every caller downstream (dashboard, group
        # membership, alert references, dedup) was left to key rows by
        # `name` instead, which collides on a renamed or duplicately-named
        # campaign/ad group. `aggregate=True` has no single entity id (the
        # row is a sum of a selection) and `key` is a segment value, not an
        # id, for a breakdown level — neither gets one.
        id_fields: dict = {}
        if level in _ENTITY and not aggregate and key.strip():
            id_fields[key_fields[0]] = key
            # Ad groups' parent campaign, in the SAME composite
            # 'customer_id:campaign_id' form group membership and alert
            # creation already require for a Google ad group (see
            # comparison_alert_create's parent_campaign_id validation) —
            # available on the row because GA_DIM_SELECT['ad_group'] already
            # selects campaign.id/name for exactly this purpose.
            if level in ("ad_group", "asset_group"):
                parent_campaign_id = a.get("campaign_id") or b.get("campaign_id")
                if parent_campaign_id:
                    id_fields["parent_campaign_id"] = f"{customer_id}:{parent_campaign_id}"
            # An asset group's own status (ENABLED / PAUSED), for the row's
            # lifecycle — `status` is an id field, so it is not a metric.
            if level == "asset_group":
                own_status = a.get("status") or b.get("status")
                if own_status:
                    id_fields["status"] = own_status

        entities.append({"name": name, **id_fields, "metrics": metrics})

    # EITHER PERIOD being cut short makes the WHOLE comparison incomplete —
    # a delta needs both sides, and a p1 that's complete against a truncated
    # p2 (or vice versa) is not a result a caller can trust either half of.
    truncated = bool(p1.get("truncated") or p2.get("truncated"))
    if truncated:
        logger.warning(
            "get_performance_comparison customer=%s level=%s — result TRUNCATED "
            "(row limit %d hit on period1=%s or period2=%s)",
            customer_id, level, GA_INSIGHTS_ROW_LIMIT, p1_spec, p2_spec,
        )
    logger.info(
        "get_performance_comparison customer=%s level=%s period1=%s period2=%s entities=%d",
        customer_id, level, p1_spec, p2_spec, len(entities),
    )
    return {
        "success": True,
        "data": {
            "period1": p1_spec,
            "period2": p2_spec,
            "level": level,
            "entities": entities,
            # Explicit, never implied: a caller (dashboard, alert evaluator)
            # must check this before treating `entities` as the whole
            # account rather than the first GA_INSIGHTS_ROW_LIMIT rows of it.
            "truncated": truncated,
            # Set only when extra_metrics were asked for and could not be read.
            **({"extra_metrics_error": extra_error} if extra_error else {}),
        },
    }

async def run_gaql_query(refresh_token: str, customer_id: str, query: str, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_run_gaql_query, refresh_token, customer_id, query, login_customer_id)

async def list_recommendations(
    refresh_token: str, customer_id: str, recommendation_type: str = None,
    login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(_sync_list_recommendations, refresh_token, customer_id, recommendation_type, login_customer_id)

async def apply_recommendation(
    refresh_token: str, customer_id: str, recommendation_resource_name: str,
    login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(_sync_apply_recommendation, refresh_token, customer_id, recommendation_resource_name, login_customer_id)

async def dismiss_recommendation(
    refresh_token: str, customer_id: str, recommendation_resource_name: str,
    login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(_sync_dismiss_recommendation, refresh_token, customer_id, recommendation_resource_name, login_customer_id)

async def get_keyword_ideas(
    refresh_token: str, customer_id: str, keywords: list = None,
    language_id: str = "1000", location_ids: list = None, page_url: str = None,
    login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(_sync_get_keyword_ideas, refresh_token, customer_id, keywords, language_id, location_ids, page_url, login_customer_id)

async def list_conversions(refresh_token: str, customer_id: str, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_list_conversions, refresh_token, customer_id, login_customer_id)

async def create_conversion_action(
    refresh_token: str, customer_id: str, name: str,
    category: str = "DEFAULT", type_: str = "WEBPAGE",
    default_value: float = 0.0, counting_type: str = "ONE_PER_CLICK",
    login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(
        _sync_create_conversion_action, refresh_token, customer_id, name, category, type_, default_value, counting_type,
        login_customer_id,
    )

async def get_conversion_performance(refresh_token: str, customer_id: str, date_range: str, login_customer_id: str = None) -> dict:
    return await asyncio.to_thread(_sync_get_conversion_performance, refresh_token, customer_id, date_range, login_customer_id)


# ===========================================================================
# DRIVE → GOOGLE ADS ASSET UPLOAD
# ===========================================================================


async def _download_drive_file(drive_token: str, file_id: str):
    """Download a file from Google Drive using the Drive API. Returns (bytes, filename, mime_type)."""
    async with httpx.AsyncClient(timeout=60) as client:
        # Get metadata first
        meta_resp = await client.get(
            f"https://www.googleapis.com/drive/v3/files/{file_id}",
            params={"fields": "name,mimeType"},
            headers={"Authorization": f"Bearer {drive_token}"},
        )
        meta_resp.raise_for_status()
        meta = meta_resp.json()
        filename = meta.get("name", file_id)
        mime = meta.get("mimeType", "")

        # Download content
        dl_resp = await client.get(
            f"https://www.googleapis.com/drive/v3/files/{file_id}",
            params={"alt": "media"},
            headers={"Authorization": f"Bearer {drive_token}"},
        )
        dl_resp.raise_for_status()
        return dl_resp.content, filename, mime


def _sync_upload_image_asset(
    refresh_token: str,
    customer_id: str,
    file_bytes: bytes,
    filename: str,
    mime: str,
    login_customer_id: str = None,
) -> dict:
    client = _build_client(refresh_token, customer_id, login_customer_id)
    asset_svc = client.get_service("AssetService")

    op = client.get_type("AssetOperation")
    asset = op.create
    asset.name = filename
    asset.image_asset.data = file_bytes
    mime_enum = MIME_TO_GOOGLE_ADS_ENUM.get(mime)
    if mime_enum:
        asset.image_asset.mime_type = client.enums.MimeTypeEnum[mime_enum]

    response = asset_svc.mutate_assets(customer_id=customer_id, operations=[op])
    resource_name = response.results[0].resource_name
    return {
        "resource_name": resource_name,
        "filename": filename,
        "mime_type": mime,
    }


async def upload_image_asset(
    google_ads_token: str,
    customer_id: str,
    file_bytes: bytes,
    filename: str,
    mime: str,
    login_customer_id: str = None,
) -> dict:
    """Upload raw image bytes as a Google Ads image asset → resource_name."""
    if mime not in SUPPORTED_ASSET_MIME_TYPES:
        supported = sorted(SUPPORTED_ASSET_MIME_TYPES)
        return {
            "error": (
                f"Unsupported file type '{mime}'. Google Ads image assets support: "
                f"{supported}. For videos, upload to YouTube first and use the video ID."
            )
        }
    if not file_bytes:
        return {"error": "empty image"}
    try:
        return await asyncio.to_thread(
            _sync_upload_image_asset,
            google_ads_token, customer_id, file_bytes, filename, mime,
            login_customer_id,
        )
    except Exception as e:
        logger.error("upload_image_asset error: %s", e)
        return {"error": _friendly_ga_error(e)}


async def upload_drive_asset(
    google_ads_token: str,
    drive_token: str,
    customer_id: str,
    file_id: str,
    login_customer_id: str = None,
) -> dict:
    try:
        file_bytes, filename, mime = await _download_drive_file(drive_token, file_id)
    except Exception as e:
        return {"error": f"Failed to download from Google Drive: {str(e)}"}

    return await upload_image_asset(
        google_ads_token, customer_id, file_bytes, filename, mime,
        login_customer_id=login_customer_id,
    )


def _extract_youtube_id(url_or_id: str) -> str:
    """Extract YouTube video ID from a URL or return as-is if already an ID."""
    patterns = [
        r"(?:youtube\.com/watch\?v=|youtu\.be/|youtube\.com/shorts/)([a-zA-Z0-9_-]{11})",
    ]
    for pattern in patterns:
        match = re.search(pattern, url_or_id)
        if match:
            return match.group(1)
    return url_or_id.strip()


def _sync_create_video_asset(
    refresh_token: str,
    customer_id: str,
    youtube_video_id: str,
    name: str,
    login_customer_id: str = None,
) -> dict:
    client = _build_client(refresh_token, customer_id, login_customer_id)
    asset_svc = client.get_service("AssetService")

    op = client.get_type("AssetOperation")
    asset = op.create
    asset.name = name
    asset.youtube_video_asset.youtube_video_id = youtube_video_id

    response = asset_svc.mutate_assets(customer_id=customer_id, operations=[op])
    resource_name = response.results[0].resource_name
    return {
        "resource_name": resource_name,
        "youtube_video_id": youtube_video_id,
        "name": name,
    }


async def create_video_asset(
    refresh_token: str,
    customer_id: str,
    youtube_url_or_id: str,
    name: str,
    login_customer_id: str = None,
) -> dict:
    video_id = _extract_youtube_id(youtube_url_or_id)
    try:
        return await asyncio.to_thread(
            _sync_create_video_asset,
            refresh_token, customer_id, video_id, name,
            login_customer_id,
        )
    except Exception as e:
        logger.error("create_video_asset error: %s", e)
        return {"error": _friendly_ga_error(e)}


# ================================================================
# EXPERIMENTS (A/B Testing)
# ================================================================

def _sync_create_experiment(
    refresh_token: str,
    customer_id: str,
    name: str,
    base_campaign_id: str,
    traffic_split_percent: int,
    start_date: str,
    end_date: str,
    suffix: str,
    experiment_type: str,
    description: str | None,
    login_customer_id: str = None,
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        exp_svc = client.get_service("ExperimentService")
        arm_svc = client.get_service("ExperimentArmService")
        campaign_svc = client.get_service("CampaignService")

        # 1. Create the Experiment
        exp_op = client.get_type("ExperimentOperation")
        exp = exp_op.create
        exp.name = name
        exp.type_ = client.enums.ExperimentTypeEnum[experiment_type.upper()]
        exp.traffic_split_percent = traffic_split_percent
        exp.start_date = start_date
        exp.end_date = end_date
        exp.suffix = suffix
        if description:
            exp.description = description

        exp_result = exp_svc.mutate_experiments(
            customer_id=customer_id,
            operations=[exp_op],
        )
        exp_rn = exp_result.results[0].resource_name
        exp_id = exp_rn.split("/")[-1]

        # 2. Control arm — base campaign
        base_rn = campaign_svc.campaign_path(customer_id, base_campaign_id)
        ctrl_op = client.get_type("ExperimentArmOperation")
        ctrl_arm = ctrl_op.create
        ctrl_arm.experiment = exp_rn
        ctrl_arm.name = "Control"
        ctrl_arm.control = True
        ctrl_arm.campaigns.append(base_rn)

        # 3. Treatment arm — Google auto-creates experiment copy campaign
        treat_op = client.get_type("ExperimentArmOperation")
        treat_arm = treat_op.create
        treat_arm.experiment = exp_rn
        treat_arm.name = "Treatment"
        treat_arm.control = False

        arm_svc.mutate_experiment_arms(
            customer_id=customer_id,
            operations=[ctrl_op, treat_op],
        )

        # 4. Schedule the experiment
        exp_svc.schedule_experiment(resource_name=exp_rn)

        return {
            "experiment_id": exp_id,
            "resource_name": exp_rn,
            "name": name,
            "traffic_split_percent": traffic_split_percent,
            "start_date": start_date,
            "end_date": end_date,
            "suffix": suffix,
            "status": "INITIATED",
            "note": (
                f"Experiment campaign created automatically as a copy of campaign {base_campaign_id} "
                f"with suffix '{suffix}'. Modify it in Google Ads UI before start_date."
            ),
        }
    except GoogleAdsException as ex:
        errors = [e.message for e in ex.failure.errors]
        logger.error("create_experiment GoogleAdsException: %s", errors)
        return {"error": "; ".join(errors)}
    except Exception as e:
        logger.error("create_experiment error: %s", e)
        return {"error": _friendly_ga_error(e)}


def _sync_get_experiment(
    refresh_token: str,
    customer_id: str,
    experiment_id: str,
    login_customer_id: str = None,
) -> dict:
    try:
        client = _build_client(refresh_token, customer_id, login_customer_id)
        ga = client.get_service("GoogleAdsService")

        query = f"""
            SELECT
                experiment.id,
                experiment.name,
                experiment.description,
                experiment.status,
                experiment.traffic_split_percent,
                experiment.start_date,
                experiment.end_date,
                experiment.suffix,
                experiment_arm.name,
                experiment_arm.control,
                metrics.clicks,
                metrics.impressions,
                metrics.cost_micros,
                metrics.conversions,
                metrics.ctr,
                metrics.average_cpc
            FROM experiment_arm
            WHERE experiment.id = {experiment_id}
        """
        response = ga.search(customer_id=customer_id, query=query)
        arms = []
        exp_meta: dict = {}
        for row in response:
            exp = row.experiment
            arm = row.experiment_arm
            m = row.metrics
            if not exp_meta:
                exp_meta = {
                    "experiment_id": str(exp.id),
                    "name": exp.name,
                    "description": exp.description,
                    "status": exp.status.name,
                    "traffic_split_percent": exp.traffic_split_percent,
                    "start_date": exp.start_date,
                    "end_date": exp.end_date,
                    "suffix": exp.suffix,
                }
            arms.append({
                "arm": arm.name,
                "control": arm.control,
                "clicks": m.clicks,
                "impressions": m.impressions,
                "cost_micros": m.cost_micros,
                "conversions": m.conversions,
                "ctr": round(m.ctr, 4),
                "average_cpc_micros": m.average_cpc,
            })
        if not exp_meta:
            return {"error": f"Experiment {experiment_id} not found"}
        return {**exp_meta, "arms": arms}
    except GoogleAdsException as ex:
        errors = [e.message for e in ex.failure.errors]
        logger.error("get_experiment GoogleAdsException: %s", errors)
        return {"error": "; ".join(errors)}
    except Exception as e:
        logger.error("get_experiment error: %s", e)
        return {"error": _friendly_ga_error(e)}


async def create_experiment(
    refresh_token: str,
    customer_id: str,
    name: str,
    base_campaign_id: str,
    traffic_split_percent: int,
    start_date: str,
    end_date: str,
    suffix: str,
    experiment_type: str,
    description: str | None,
    login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(
        _sync_create_experiment,
        refresh_token, customer_id, name, base_campaign_id,
        traffic_split_percent, start_date, end_date,
        suffix, experiment_type, description,
        login_customer_id,
    )


async def get_experiment(
    refresh_token: str,
    customer_id: str,
    experiment_id: str,
    login_customer_id: str = None,
) -> dict:
    return await asyncio.to_thread(
        _sync_get_experiment,
        refresh_token, customer_id, experiment_id,
        login_customer_id,
    )
