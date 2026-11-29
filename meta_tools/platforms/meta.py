"""
Meta Ads platform — calls the Meta Graph API directly.
API version: v21.0
Docs:  https://developers.facebook.com/docs/marketing-api/reference
"""

import asyncio
import base64
import hashlib
import json
import logging
import os
import re
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse, parse_qs, urlencode, urlunparse, quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from urllib.parse import urlparse, parse_qs, urlencode, urlunparse, quote

import httpx

from config import ALLOWED_IMAGE_DIR
from constants.constant import (
    TREE_CAMPAIGN_STATUSES, TREE_FIELDS, TREE_PAGE_DEFAULT_LIMIT,
    GRAPH_BASE, ME_ACCOUNTS_PATH, META_BATCH_LIMIT, INSIGHTS_FIELDS,
    META_BREAKDOWNS, META_ACTION_BREAKDOWNS,
    INSIGHTS_IDENTITY_FIELDS, INSIGHTS_DIRECT_FIELDS,
    INSIGHTS_ACTION_DERIVED_FIELDS, INSIGHTS_ACTION_VALUE_FIELDS,
    INSIGHTS_EXTRA_FIELDS, INSIGHTS_EXTRA_ARRAY_FIELDS, INSIGHTS_RAW_FIELDS,
    TZ_QUALIFIED_PATTERN, NAIVE_TIME_FORMATS,
)
from constants.message import NO_UPDATE_FIELDS
import upstream_trace

logger = logging.getLogger(__name__)
# httpx logs every request URL at INFO and some Graph URLs carry the token; keep
# it at WARNING however the service is started.
for _noisy in ("httpx", "httpcore"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

# Ad-creative calls use v22.0: the IG identity field `instagram_actor_id` was
# renamed to `instagram_user_id` at v22.0 and the legacy field was retired
# (~Jan 2026). Page-Backed Instagram ids are only accepted via the new field on
# v22+. The rest of the integration stays on GRAPH_BASE (v21.0).
_GRAPH_BASE_V22 = (
    GRAPH_BASE.replace("/v21.0", "/v22.0")
    if "/v21.0" in GRAPH_BASE
    else "https://graph.facebook.com/v22.0"
)

# ---------------------------------------------------------------------------
# Retry configuration
# ---------------------------------------------------------------------------
_MAX_RETRIES = 3
_BASE_BACKOFF = 1.0  # seconds; doubles per attempt: 1s, 2s, 4s
# Whole-call budget across attempts and backoff. llm_service reads the same variable and
# waits budget + 30s for QC, so set it in the shared env, never in one service alone.
_CALL_BUDGET_S = float(os.environ.get("META_CALL_BUDGET_S", "60"))
_ATTEMPT_TIMEOUT_S = 30.0
_MIN_ATTEMPT_S = 5.0  # not worth starting an attempt with less left
_RETRYABLE_HTTP_CODES = frozenset({429, 500, 502, 503, 504})
# Transient Meta error codes: Service unavailable (1,2), rate limit (4,17,341)
_RETRYABLE_FB_CODES = frozenset({1, 2, 4, 17, 341})


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

# The rulebook's "user declined this" marker. Guarded here as well as upstream:
# a direct tool call reaches this module without passing through the shaper.
_SKIP = "__SKIP__"

# Graph puts the caller's token in every `paging.next` / `paging.previous` URL it
# returns (`?access_token=…`). Anything handed back to the caller is scrubbed so
# the token cannot reach tool output, traces or logs.
_SECRET_QS_RE = re.compile(
    r"(?<=[?&])(?:access_token|appsecret_proof|client_secret|fb_exchange_token)=[^&\s\"'\\]*&?",
    re.I,
)
_BARE_TOKEN_RE = re.compile(r"\bEAA[A-Za-z0-9]{20,}")


def _scrub_urls(obj: Any) -> Any:
    """`obj` with credential query params removed from every string in it.

    Query params only, never dict keys: page tokens fetched on purpose
    (`fields=id,access_token`) must stay usable by the caller inside this module.
    """
    if isinstance(obj, str):
        return _SECRET_QS_RE.sub("", obj) if "=" in obj else obj
    if isinstance(obj, dict):
        return {k: _scrub_urls(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_scrub_urls(v) for v in obj]
    return obj


def _make_error(message: str, code: str | None = None, error_type: str = "api",
                subcode: str | int | None = None) -> dict:
    """Standardized error envelope used by all functions in this module.

    `subcode` is load-bearing: it is the only thing separating an ad-account
    throttle (code 17 + 1487742) from a user-wide one (bare 17), which need
    different amounts of stopping. Omitted means "not reported", never zero.
    """
    message = _BARE_TOKEN_RE.sub("[redacted]", _scrub_urls(message)) if isinstance(message, str) else message
    err: dict = {
        "message": message,
        "code": code or "UNKNOWN",
        "type": error_type,
    }
    if subcode not in (None, ""):
        err["subcode"] = str(subcode)
    return {"error": err}


def _all_reasons(err: dict) -> str:
    """Every reason Meta gave for one rejection, joined — it sends several at once."""
    blamed = err.get("error_data")
    if isinstance(blamed, str):
        # error_data is a dict on some endpoints and a JSON string on others.
        try:
            blamed = json.loads(blamed)
        except (ValueError, TypeError):
            blamed = None
    specs = blamed.get("blame_field_specs") if isinstance(blamed, dict) else None
    # Each spec is a path split into segments: ["targeting","geo_locations"].
    fields = [".".join(str(x) for x in spec) if isinstance(spec, (list, tuple)) else str(spec)
              for spec in (specs or [])]

    out: list[str] = []
    for value in (err.get("error_user_title"), err.get("error_user_msg"), err.get("message"),
                  "Fields at fault: " + ", ".join(fields) if fields else ""):
        text = str(value or "").strip().rstrip(".")
        # Deduped: message and error_user_msg are often the same sentence.
        if text and text.casefold() not in {o.casefold() for o in out}:
            out.append(text)
    return "; ".join(out) or str(err)


def _strip_none(d: dict) -> dict:
    """Remove None-valued keys before sending to the API."""
    return {k: v for k, v in d.items() if v is not None}


def _strip_paging_tokens(result: dict) -> dict:
    """Remove access_token from paging.next and paging.previous URLs before returning to callers."""
    paging = result.get("paging")
    if not paging:
        return result
    for key in ("next", "previous"):
        url = paging.get(key)
        if not url:
            continue
        parsed = urlparse(url)
        params = parse_qs(parsed.query, keep_blank_values=True)
        params.pop("access_token", None)
        clean_query = urlencode({k: v[0] for k, v in params.items()})
        paging[key] = urlunparse(parsed._replace(query=clean_query))
    return result


def _is_retryable(http_status: int, fb_code: int | None) -> bool:
    return (
        http_status in _RETRYABLE_HTTP_CODES
        or (fb_code is not None and fb_code in _RETRYABLE_FB_CODES)
    )


def _attempt_timeout(started: float) -> float | None:
    """Seconds the next attempt may take, or None when the call budget is spent."""
    left = _CALL_BUDGET_S - (time.monotonic() - started)
    return min(_ATTEMPT_TIMEOUT_S, left) if left >= _MIN_ATTEMPT_S else None


def _may_retry(attempt: int, started: float, backoff: float) -> bool:
    """Decided after a failed attempt: another try must still fit in the budget."""
    left = _CALL_BUDGET_S - (time.monotonic() - started) - backoff
    return attempt < _MAX_RETRIES and left >= _MIN_ATTEMPT_S


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _req_id() -> str:
    """Short trace ID for correlating log lines within a single request."""
    return hashlib.md5(f"{time.monotonic_ns()}".encode()).hexdigest()


def _idempotency_key(*parts: Any) -> str:
    raw = "|".join(str(p) for p in parts if p is not None)
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


# ---------------------------------------------------------------------------
# HTTP helpers — GET and POST with exponential backoff retry
# ---------------------------------------------------------------------------

async def _get(path: str, token: str, params: dict | None = None) -> dict:
    rid = _req_id()
    p = {**(params or {}), "access_token": token}
    url = f"{GRAPH_BASE}/{path}"
    safe_params = {k: v for k, v in p.items() if k != "access_token"}
    logger.info("[%s] GET /%s params=%s", rid, path, safe_params)
    upstream_trace.record("GET", url, p)
    started = time.monotonic()
    last_error = _make_error("Request timed out after retries", "TIMEOUT", "internal")
    made = 0
    for attempt in range(1, _MAX_RETRIES + 1):
        timeout = _attempt_timeout(started)
        if timeout is None:
            break
        made = attempt
        backoff = _BASE_BACKOFF * (2 ** (attempt - 1))
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.get(
                    url,
                    params={k: v for k, v in p.items() if k != "access_token"},
                    headers={"Authorization": f"Bearer {token}"},
                )
        except httpx.TimeoutException:
            last_error = _make_error("Request timed out after retries", "TIMEOUT", "internal")
            if _may_retry(attempt, started, backoff):
                logger.warning("[%s] GET /%s timeout (attempt %d), retrying in %.1fs", rid, path, attempt, backoff)
                await asyncio.sleep(backoff)
                continue
            break
        except httpx.RequestError as exc:
            last_error = _make_error(f"Network error: {exc}", "NETWORK_ERROR", "internal")
            if _may_retry(attempt, started, backoff):
                logger.warning("[%s] GET /%s network error (attempt %d): %s", rid, path, attempt, exc)
                await asyncio.sleep(backoff)
                continue
            break

        try:
            data = resp.json()
        except Exception:
            logger.error("[%s] GET /%s non-JSON response (HTTP %d): %s", rid, path, resp.status_code, resp.text[:300])
            return _make_error(resp.text[:500], str(resp.status_code), "api")

        if isinstance(data, dict) and "error" in data:
            err = data["error"]
            fb_code = err.get("code")
            user_msg = err.get("error_user_msg") or err.get("message", str(err))
            subcode  = err.get("error_subcode", "")
            if _is_retryable(resp.status_code, fb_code) and _may_retry(attempt, started, backoff):
                logger.warning("[%s] GET /%s retryable error fb_code=%s (attempt %d), retrying in %.1fs", rid, path, fb_code, attempt, backoff)
                await asyncio.sleep(backoff)
                continue
            logger.warning("[%s] GET /%s API error: %s (HTTP %d code=%s subcode=%s fbtrace=%s attempt=%d elapsed_ms=%d usage=%s)",
                           rid, path, user_msg, resp.status_code, fb_code, subcode, err.get("fbtrace_id", ""), attempt,
                           (time.monotonic() - started) * 1000, resp.headers.get("x-business-use-case-usage"))
            logger.debug("[%s] GET /%s full error body: %s", rid, path, err)
            return _make_error(user_msg, str(fb_code or ""), "api", subcode)

        logger.info("[%s] GET /%s → HTTP %d attempt=%d elapsed_ms=%d usage=%s", rid, path, resp.status_code, attempt,
                    (time.monotonic() - started) * 1000, resp.headers.get("x-business-use-case-usage"))
        return _scrub_urls(data)

    err = last_error["error"]
    logger.error("[%s] GET /%s %s after %d attempts elapsed_ms=%d budget_s=%.0f: code=%s %s",
                 rid, path, "timed out" if err["code"] == "TIMEOUT" else "failed", made,
                 _elapsed_ms(started), _CALL_BUDGET_S, err["code"], err["message"])
    return last_error


def _next_request(paging: dict | None) -> tuple[str, dict] | None:
    """`(path, params)` for Meta's `paging.next` URL, ready to hand to `_get`.

    The URL is absolute and carries the access token; `_get` adds GRAPH_BASE and
    the token itself, so the version prefix and `access_token` are stripped here.
    Following `next` (rather than rebuilding `after=`) works for cursor- AND
    offset-paged edges alike, and for responses we did not build the request for
    (batch sub-request bodies).
    """
    url = (paging or {}).get("next")
    if not url:
        return None
    parsed = urlparse(url)
    path = re.sub(r"^/v\d+(\.\d+)?/", "", parsed.path).lstrip("/")
    params = {k: v[0] for k, v in parse_qs(parsed.query, keep_blank_values=True).items()
              if k != "access_token"}
    return path, params


async def _drain(first: Any, token: str, *, max_rows: int | None = None) -> Any:
    """Every row of a paged Graph response, following `paging.next` to the end.

    `first` is an already-fetched first page (from `_get`, or a batch sub-request
    body). Returns the same envelope with `data` holding every row and `paging`
    dropped; other top-level keys of the first page (e.g. `summary` on comments
    and reactions) are kept.

    NO CEILING ON ROWS unless the caller states one. A fixed cap returns a clipped
    list the caller cannot tell from a complete one, and everything past the cap
    is then reported as "not available" — that is how lead form 258 of 680 was
    rejected (2026-09-17). `max_rows` is only for tools whose caller asked for a
    number of rows (posts/comments/reactions `limit`); stopping there sets
    `has_more: true` so the caller still knows more exist.

    Ending the loop is the cursor's job: Meta stops sending `paging.next` at the
    end of an edge. The repeated-URL guard is the only backstop, for a cursor
    that does not advance.

    A failure on a LATER page keeps the rows already collected and marks the
    result `partial: true` with `partial_error` — a partial list still resolves
    most lookups, but it must never pass for a complete one. A first-page error
    is returned unchanged.
    """
    if not isinstance(first, dict) or first.get("error"):
        return first
    rows: list = list(first.get("data") or [])
    out = {k: v for k, v in first.items() if k not in ("data", "paging")}
    paging = first.get("paging")
    seen: set[str] = set()
    pages = 1
    while rows:
        nxt = _next_request(paging)
        if max_rows is not None and len(rows) >= max_rows:
            if nxt or len(rows) > max_rows:
                out["has_more"] = True
            rows = rows[:max_rows]
            break
        if not nxt:
            break
        key = nxt[0] + "?" + json.dumps(nxt[1], sort_keys=True)
        if key in seen:
            logger.warning("paged GET /%s repeated cursor, stopping at %d row(s)", nxt[0], len(rows))
            break
        seen.add(key)
        res = await _get(nxt[0], token, nxt[1])
        if not isinstance(res, dict) or res.get("error"):
            logger.warning("paged GET /%s failed on page %d, keeping %d row(s) as partial",
                           nxt[0], pages + 1, len(rows))
            out["partial"] = True
            out["partial_error"] = (res or {}).get("error") if isinstance(res, dict) else str(res)
            break
        data = res.get("data") or []
        pages += 1
        if not data:
            break
        rows.extend(data)
        paging = res.get("paging")
    out["data"] = rows
    if pages > 1:
        logger.info("paged GET collected %d row(s) over %d page(s)", len(rows), pages)
    return out


async def _as_is(value: Any) -> Any:
    return value


async def _get_all(path: str, token: str, params: dict | None = None,
                   *, page_size: int = 100, max_rows: int | None = None) -> dict:
    """Every row on an edge — `_get` for page 1, then `_drain` to the end.

    Use this for any list edge. A single un-paginated `_get` silently caps at
    Meta's default page size (25 unless a limit says otherwise). `page_size` is
    the size of each REQUEST, not a cap on the total; see `_drain` for
    `max_rows`, `partial` and the termination rules.
    """
    first = await _get(path, token, {**(params or {}), "limit": page_size})
    return await _drain(first, token, max_rows=max_rows)


async def _post(path: str, token: str, data: dict | None = None, base: str | None = None) -> dict:
    rid = _req_id()
    payload = _strip_none(data or {})
    payload["access_token"] = token
    url = f"{base or GRAPH_BASE}/{path}"
    safe_payload = {k: v for k, v in payload.items() if k != "access_token"}
    logger.info("[%s] POST /%s payload=%s", rid, path, safe_payload)
    upstream_trace.record("POST", url, payload)
    started = time.monotonic()
    last_error = _make_error("Request timed out after retries", "TIMEOUT", "internal")
    made = 0
    for attempt in range(1, _MAX_RETRIES + 1):
        timeout = _attempt_timeout(started)
        if timeout is None:
            break
        made = attempt
        backoff = _BASE_BACKOFF * (2 ** (attempt - 1))
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(url, data=payload)
        except httpx.TimeoutException:
            last_error = _make_error("Request timed out after retries", "TIMEOUT", "internal")
            if _may_retry(attempt, started, backoff):
                logger.warning("[%s] POST /%s timeout (attempt %d), retrying in %.1fs", rid, path, attempt, backoff)
                await asyncio.sleep(backoff)
                continue
            break
        except httpx.RequestError as exc:
            last_error = _make_error(f"Network error: {exc}", "NETWORK_ERROR", "internal")
            if _may_retry(attempt, started, backoff):
                logger.warning("[%s] POST /%s network error (attempt %d): %s", rid, path, attempt, exc)
                await asyncio.sleep(backoff)
                continue
            break

        try:
            result = resp.json()
        except Exception:
            logger.error("[%s] POST /%s non-JSON response (HTTP %d): %s", rid, path, resp.status_code, resp.text[:300])
            return _make_error(resp.text[:500], str(resp.status_code), "api")

        if isinstance(result, dict) and "error" in result:
            err = result["error"]
            fb_code = err.get("code")
            if _is_retryable(resp.status_code, fb_code) and _may_retry(attempt, started, backoff):
                logger.warning("[%s] POST /%s retryable error fb_code=%s (attempt %d), retrying in %.1fs", rid, path, fb_code, attempt, backoff)
                await asyncio.sleep(backoff)
                continue
            # All of them, not the first: this is the bulk sheet's Reason column.
            user_msg  = _all_reasons(err)
            subcode   = err.get("error_subcode", "")
            fbtrace   = err.get("fbtrace_id", "")
            logger.warning(
                "[%s] POST /%s API error: %s (code=%s subcode=%s fbtrace=%s elapsed_ms=%d usage=%s)",
                rid, path, user_msg, fb_code, subcode, fbtrace, (time.monotonic() - started) * 1000,
                resp.headers.get("x-business-use-case-usage"),
            )
            logger.debug("[%s] POST /%s full error body: %s", rid, path, err)
            return _make_error(user_msg, str(fb_code or ""), "api", subcode)

        logger.info("[%s] POST /%s → HTTP %d id=%s elapsed_ms=%d", rid, path, resp.status_code, result.get("id"),
                    (time.monotonic() - started) * 1000)
        return _scrub_urls(result)

    err = last_error["error"]
    logger.error("[%s] POST /%s %s after %d attempts elapsed_ms=%d budget_s=%.0f: code=%s %s",
                 rid, path, "timed out" if err["code"] == "TIMEOUT" else "failed", made,
                 _elapsed_ms(started), _CALL_BUDGET_S, err["code"], err["message"])
    return last_error


async def _batch(token: str, requests: list) -> list:
    """Send up to 50 sub-requests in a single Meta Graph API batch call.

    Each item in `requests` must have 'method' and 'relative_url'.
    Returns a list of {code, headers, body} dicts — body is a JSON string.
    """
    upstream_trace.record(
        "POST", GRAPH_BASE,
        {"batch": [{"method": r.get("method"), "relative_url": r.get("relative_url")}
                   for r in requests]},
    )
    started = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post(
                GRAPH_BASE,
                data={"access_token": token, "batch": json.dumps(requests)},
            )
    except Exception as exc:
        logger.error("BATCH n=%d failed elapsed_ms=%d: %r", len(requests), (time.monotonic() - started) * 1000, exc)
        raise
    try:
        data = resp.json()
        logger.info("BATCH n=%d → HTTP %d elapsed_ms=%d failed_items=%s usage=%s", len(requests), resp.status_code,
                    (time.monotonic() - started) * 1000,
                    sum(1 for i in data if (i or {}).get("code") != 200) if isinstance(data, list) else data,
                    resp.headers.get("x-business-use-case-usage"))
        if not isinstance(data, list):
            # Meta returned a top-level error (e.g. OAuthException, invalid token)
            # instead of a batch response list — propagate it to every sub-request slot.
            error_body = json.dumps({"error": _scrub_urls(data)})
            return [{"code": resp.status_code, "body": error_body}] * len(requests)
        return _scrub_urls(data)
    except Exception:
        return [{"code": 500, "body": json.dumps({"error": _scrub_urls(resp.text)})}] * len(requests)


# ---------------------------------------------------------------------------
# Scheduled times — qualifying them with the ad account's timezone
# ---------------------------------------------------------------------------
# Why this exists, and the formats it accepts, are in constants.constant
# (TZ_QUALIFIED_PATTERN / NAIVE_TIME_FORMATS).

_TZ_QUALIFIED_RE = re.compile(TZ_QUALIFIED_PATTERN)

_ACCOUNT_TZ_CACHE: dict[str, str] = {}


def _needs_account_tz(value: str | None) -> bool:
    """True when `value` is a datetime we would otherwise hand to Meta as UTC."""
    text = str(value or "").strip()
    return bool(text) and not _TZ_QUALIFIED_RE.search(text)


async def _account_timezone(token: str, account_id: str) -> str | None:
    """IANA zone name for an ad account ("Asia/Kolkata"), cached per process."""
    if account_id in _ACCOUNT_TZ_CACHE:
        return _ACCOUNT_TZ_CACHE[account_id] or None
    result = await _get(account_id, token, {"fields": "timezone_name"})
    name = result.get("timezone_name") if isinstance(result, dict) else None
    # Cached either way: a failed lookup on a 50-row sheet should cost one call,
    # not fifty. "" is the negative entry.
    _ACCOUNT_TZ_CACHE[account_id] = name or ""
    if not name:
        logger.warning("account %s returned no timezone_name — scheduled times go "
                       "out unqualified and Meta will read them as UTC", account_id)
    return name or None


async def _qualify_time(token: str, account_id: str | None, value: str | None) -> str | None:
    """Stamp the ad account's UTC offset on a naive datetime.

    Resolved from the zone NAME, not Meta's `timezone_offset_hours_utc`: that
    field is the account's offset *today*, which is the wrong one for a flight
    starting the other side of a DST change. ZoneInfo computes the offset in
    force at the scheduled wall time.

    Anything unparseable, or an account whose zone we cannot resolve, is passed
    through untouched — the old behaviour — rather than failing the create.
    """
    if not account_id or not _needs_account_tz(value):
        return value
    text = str(value).strip()
    tz_name = await _account_timezone(token, account_id)
    if not tz_name:
        return value
    try:
        tz = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError):
        logger.warning("unknown timezone %r on account %s — sending %r unqualified",
                       tz_name, account_id, text)
        return value
    for fmt in NAIVE_TIME_FORMATS:
        try:
            parsed = datetime.strptime(text, fmt)
        except ValueError:
            continue
        stamped = parsed.replace(tzinfo=tz).strftime("%Y-%m-%dT%H:%M:%S%z")
        logger.info("qualified time %s → %s (%s, account %s)", text, stamped, tz_name, account_id)
        return stamped
    logger.warning("unrecognised datetime %r on account %s — sending unqualified",
                   text, account_id)
    return value


async def _account_id_for_campaign(token: str, campaign_id: str) -> str | None:
    """`act_<id>` owning a campaign — for the paths that take no account_id."""
    result = await _get(str(campaign_id), token, {"fields": "account_id"})
    acct = result.get("account_id") if isinstance(result, dict) else None
    if not acct:
        return None
    acct = str(acct)
    return acct if acct.startswith("act_") else f"act_{acct}"


# ---------------------------------------------------------------------------
# Ad Accounts
# ---------------------------------------------------------------------------

# Meta returns these monetary fields in the currency's smallest unit (cents/
# paise), e.g. INR 1,500.00 arrives as "150000". Divide by 100 to get the
# amount in major units before exposing it to downstream consumers.
_MONETARY_CENT_FIELDS = ("spend_cap", "amount_spent", "balance")


def _cents_to_major(account: dict) -> dict:
    """Convert Meta's cent-denominated monetary fields to major currency units."""
    if not isinstance(account, dict):
        return account
    for field in _MONETARY_CENT_FIELDS:
        value = account.get(field)
        if value is None:
            continue
        try:
            account[field] = round(int(value) / 100, 2)
        except (TypeError, ValueError):
            pass  # leave non-numeric values untouched
    return account


async def get_ad_accounts(token: str, limit: int, user_id: str = "me", after: str | None = None,
                          max_rows: int | None = None) -> dict:
    params: dict = {
        "fields": (
            "id,name,account_status,currency,spend_cap,"
            "amount_spent,timezone_name"
        ),
        "limit": limit,
    }
    if after:
        params["after"] = after
    # Every account, not one page — `limit` is the per-request page size.
    result = await _drain(await _get(f"{user_id}/adaccounts", token, params), token, max_rows=max_rows)
    if isinstance(result, dict) and not result.get("error"):
        for account in result.get("data", []):
            _cents_to_major(account)
        result["next_cursor"] = None
    return result


async def get_account_info(token: str, account_id: str) -> dict:
    result = await _get(
        account_id,
        token,
        {
            "fields": (
                "id,name,account_status,currency,spend_cap,amount_spent,"
                "timezone_name,balance"
            )
        },
    )
    return _cents_to_major(result)


async def bulk_get_account_info(token: str, account_ids: list) -> dict:
    fields = (
        "id,name,account_status,currency,spend_cap,amount_spent,"
        "timezone_name,balance"
    )
    requests = [{"method": "GET", "relative_url": f"{aid}?fields={fields}"} for aid in account_ids]
    raw = await _batch(token, requests)
    return {
        aid: (_cents_to_major(json.loads(r["body"])) if r["code"] == 200 else {"error": json.loads(r["body"])})
        for aid, r in zip(account_ids, raw)
    }


async def list_pixels(token: str, account_id: str) -> dict:
    """The account's Meta Pixels (id + name) — for OFFSITE_CONVERSIONS/VALUE
    promoted_object.pixel_id selection.

    Paged: this is matched against by the pixel resolver and by deps.py, so a
    truncated list reports a real pixel as "not available" (see _get_all).
    """
    if account_id and not str(account_id).startswith("act_"):
        account_id = f"act_{account_id}"
    return await _get_all(f"{account_id}/adspixels", token, {"fields": "id,name"})


async def list_custom_audiences(token: str, account_id: str, limit: int = 500) -> dict:
    """The account's Custom + Lookalike audiences (id + name + subtype).

    The rulebook's `tool(custom_audience)` resolver has always named this tool —
    it turns the audience NAMES a sheet carries back into the
    targeting.custom_audiences[].id shape Meta takes — but the tool itself was
    never built, so every include/exclude audience resolved to "I couldn't list
    this account's audiences" (found 2026-09-17).
    """
    if account_id and not str(account_id).startswith("act_"):
        account_id = f"act_{account_id}"
    return await _get_all(f"{account_id}/customaudiences", token,
                          {"fields": "id,name,subtype"},
                          page_size=min(int(limit) or 100, 500))


async def list_saved_audiences(token: str, account_id: str, limit: int = 500) -> dict:
    """The account's SAVED audiences (id + name + the targeting behind them).

    A different object from a Custom Audience and not interchangeable with one: a
    Custom Audience is a list of PEOPLE that joins `targeting.custom_audiences`,
    while a Saved Audience IS a targeting spec (geo, age, interests) and has no
    slot in targeting at all. They are neighbours in Ads Manager and their ids
    look identical, so one gets pasted for the other — live 2026-10-01,
    120253429762050683 in an Include Audiences cell, reported as "no audience
    with id … exists on this ad account" because it is absent from
    /customaudiences, which is true and useless.

    `sentence_lines` is Meta's own plain-English rendering ("People who live in
    Pune, aged 30-58 …"), which is what makes this readable to a human deciding
    what to put in the sheet's targeting columns.
    """
    if account_id and not str(account_id).startswith("act_"):
        account_id = f"act_{account_id}"
    # _get_all, for the same reason every other lookup list uses it: a capped
    # page answers "no such audience" for everything past the cap.
    return await _get_all(f"{account_id}/saved_audiences", token,
                          {"fields": "id,name,sentence_lines,time_created"},
                          page_size=min(int(limit) or 100, 500))


async def get_saved_audience(token: str, saved_audience_id: str) -> dict:
    """One Saved Audience, with the full `targeting` object it stores."""
    return await _get(
        f"{saved_audience_id}",
        token,
        {"fields": "id,name,sentence_lines,targeting,time_created,time_updated"},
    )


async def list_custom_conversions(token: str, account_id: str, limit: int = 500) -> dict:
    """The account's Custom Conversions (id + name + the event/rule behind it).

    A Custom Conversion is a SAVED, rule-based conversion object
    (`promoted_object.custom_conversion_id`), and it is a different thing from a
    custom-NAMED pixel event (`promoted_object.custom_event_str`) even though
    both read back as custom_event_type=OTHER. Live on act_309731957: "Test
    Event" (4469784129931044) fires on PageView where the URL contains
    www.google.com.
    """
    if account_id and not str(account_id).startswith("act_"):
        account_id = f"act_{account_id}"
    return await _get_all(f"{account_id}/customconversions", token,
                          {"fields": "id,name,custom_event_type,rule"},
                          page_size=min(int(limit) or 100, 500))


async def list_catalogs(token: str, account_id: str) -> dict:
    """Product Catalogs this ad account can promote (id + name).

    Catalogs are owned by a BUSINESS, not by an ad account, and the AdAccount
    node has no `product_catalogs` edge at all — asking for one returns
    "(#100) Tried accessing nonexisting field (product_catalogs)", verified
    live 2026-09-17 on act_309731957. So this walks the user's businesses and
    collects what each one owns, which is the only path that exists.

    `account_id` is accepted (and normalised) to keep the resolver's
    args_from contract — every other list tool is account-scoped — but Meta
    gives no way to narrow catalogs to one ad account, so the full set the user
    can reach is returned and the name match picks from it.

    Catalogs SHARED with the business are included too, tagged `shared: true`
    with the owning `business`: a Collaborative Ads catalog segment belongs to
    the retailer and reaches the brand through `client_product_catalogs`, so an
    owned-only list can never offer it.
    """
    if account_id and not str(account_id).startswith("act_"):
        account_id = f"act_{account_id}"

    businesses = await _get_all("me/businesses", token, {"fields": "id,name"})
    if isinstance(businesses, dict) and businesses.get("error"):
        return businesses

    seen: set[str] = set()
    rows: list = []
    # Every business, not a fixed count: a catalog in a business past any cap
    # would be reported "not available" exactly like a missing one.
    for biz in (businesses.get("data") or []):
        bid = str(biz.get("id") or "")
        if not bid:
            continue
        owned = await _get_all(f"{bid}/owned_product_catalogs", token,
                               {"fields": "id,name,product_count"})
        for row in ((owned or {}).get("data") or []):
            rid = str(row.get("id") or "")
            if rid and rid not in seen:
                seen.add(rid)
                rows.append(row)
        shared = await _get_all(f"{bid}/client_product_catalogs", token,
                                {"fields": "id,name,product_count,business{id,name}"})
        # Not every business may read this edge; that must not hide its owned catalogs.
        if isinstance(shared, dict) and shared.get("error"):
            logger.info("list_catalogs: shared catalogs unavailable for business %s: %s",
                        bid, shared.get("error"))
            continue
        for row in ((shared or {}).get("data") or []):
            rid = str(row.get("id") or "")
            if rid and rid not in seen:
                seen.add(rid)
                rows.append({**row, "shared": True})
    return {"data": rows}


async def list_product_sets(token: str, catalog_id: str) -> dict:
    """Product Sets inside one catalog (id + name).

    Scoped by catalog because that is what a product set belongs to — an ad set
    may only use a set from the catalog its campaign promotes, and the rulebook
    passes that catalog id through as the resolver's scope.
    """
    return await _get_all(f"{catalog_id}/product_sets", token,
                          {"fields": "id,name,product_count"})


async def resolve_business_ids(token: str, account_id: str) -> list[str]:
    """Business Manager id(s) whose catalogs this ad account can use.

    Product Catalogs are owned by a BUSINESS, not by an ad account — there is no
    `act_<id>/product_catalogs` edge (live-confirmed: "Tried accessing
    nonexisting field (product_catalogs)"). So the owning business has to be
    resolved first, and it cannot be read from the account alone:

      act_1231674460719224 → business = 628072916082649   ✓
      act_309731957        → NO `business` field at all   ✗  (not BM-owned;
                             only `owner: 26707652688838932`)

    Both live-verified 2026-08-11. The account's own `business` is preferred
    when present — it is the precise answer for a user who belongs to several
    businesses — and `/me/businesses` is the fallback for accounts that aren't
    Business-Manager-owned. Returns [] when neither yields anything, so callers
    can report "no business" rather than silently listing nothing.
    """
    if account_id and not str(account_id).startswith("act_"):
        account_id = f"act_{account_id}"

    acct = await _get(account_id, token, {"fields": "business"})
    biz = acct.get("business") if isinstance(acct, dict) else None
    if isinstance(biz, dict) and biz.get("id"):
        return [str(biz["id"])]

    mine = await _get_all("me/businesses", token, {"fields": "id,name"})
    return [str(b["id"]) for b in (mine.get("data") or []) if b.get("id")]

async def create_catalog(
    token: str,
    account_id: str,
    name: str,
    vertical: str = "commerce",
) -> dict:
    """Create a Product Catalog on the ad account's owning Business.

    Takes an `account_id` rather than a business id on purpose — catalogs are
    business-owned, but callers work in ad-account terms, so the business is
    resolved here via the same helper `list_catalogs` uses (see
    resolve_business_ids for why the account alone is not enough).

    `vertical` is lowercase; see _VALID_CATALOG_VERTICALS. When the account maps
    to several businesses the FIRST is used and the choice is logged — creating
    the same catalog in every business would be worse than picking one.
    """
    if not str(name or "").strip():
        return _make_error("name is required to create a catalog",
                           "MISSING_PARAM", "validation")

    business_ids = await resolve_business_ids(token, account_id)
    if not business_ids:
        return _make_error(
            "No Business Manager found for this ad account — a Product Catalog "
            "must be created on a business. Connect the ad account to a "
            "Business Manager first.",
            "NO_BUSINESS",
            "validation",
        )
    business_id = business_ids[0]
    if len(business_ids) > 1:
        logger.warning(
            "create_catalog: account %s maps to %d businesses %s — creating in %s",
            account_id, len(business_ids), business_ids, business_id,
        )

    result = await _post(
        f"{business_id}/owned_product_catalogs", token,
        {"name": name, "vertical": vertical},
    )
    if "error" not in result:
        logger.info("create_catalog business=%s name=%s vertical=%s → %s",
                    business_id, name, vertical, result.get("id"))
        result["business_id"] = business_id
    return result


# Rows per /batch call. Meta's documented ceiling is far higher, but one product
# per call hit "(#80014) There have been too many calls" during live probing, so
# rows are chunked. Mirrors the batch-read chunking at _batch_get_insights.
_CATALOG_BATCH_CHUNK = 500

# Feed-file field names → the names the /batch endpoint actually accepts.
# Live-verified 2026-08-11: sending the feed names inside `data` fails with
# 'Invalid keys "retailer_id, link, image_link" were found in param "data"'.
_BATCH_FIELD_RENAMES = {"link": "url", "image_link": "image_url"}


async def catalog_batch_upsert(
    token: str,
    catalog_id: str,
    products: list,
) -> dict:
    """Upsert products into a catalog via the Catalog Batch API.

    `products` is a list of flat row dicts, each carrying `retailer_id` plus the
    product fields. Two wire-format concerns are handled here because they are
    Graph shape, not business rules:

      * `retailer_id` belongs at the REQUEST level, never inside `data`
      * feed-file names are renamed (_BATCH_FIELD_RENAMES)

    Everything else is passed through untouched, and Meta's response is returned
    as-is. That response is BOTH synchronous and asynchronous (live-verified):

      handles           — accepted rows, processed async; poll check_batch_status
      validation_status — rows rejected NOW, each named by retailer_id with a
                          human-readable message ("Param data[price] must be a
                          number"), suitable for showing the user directly

    Deliberately does NOT enforce required fields. Meta creates a product from
    `retailer_id` alone — every one of name/price/description/availability/
    condition/brand/image_url was droppable in probing — so strict validation
    belongs in the caller that parses the user's spreadsheet, not here.
    """
    if not isinstance(products, list) or not products:
        return _make_error("products must be a non-empty list of rows",
                           "MISSING_PARAM", "validation")

    requests: list[dict] = []
    for i, row in enumerate(products):
        if not isinstance(row, dict):
            return _make_error(f"products[{i}] must be an object",
                               "VALIDATION", "validation")
        rid = str(row.get("retailer_id") or "").strip()
        if not rid:
            return _make_error(
                f"products[{i}] is missing retailer_id — it is the only field "
                "Meta requires and the key every upsert is matched on.",
                "MISSING_RETAILER_ID", "validation",
            )
        data = {
            _BATCH_FIELD_RENAMES.get(k, k): v
            for k, v in row.items()
            if k != "retailer_id" and v is not None and v != ""
        }
        requests.append({"method": "UPDATE", "retailer_id": rid, "data": data})

    handles: list = []
    validation: list = []
    for start in range(0, len(requests), _CATALOG_BATCH_CHUNK):
        chunk = requests[start:start + _CATALOG_BATCH_CHUNK]
        resp = await _post(f"{catalog_id}/batch", token, {
            "allow_upsert": "true",
            "requests": json.dumps(chunk),
        })
        if "error" in resp:
            # Report what already landed rather than losing it on a later failure.
            return {"error": resp["error"], "handles": handles,
                    "validation_status": validation,
                    "rows_submitted": start}
        handles.extend(resp.get("handles") or [])
        validation.extend(resp.get("validation_status") or [])

    # validation_status only covers Meta's SYNCHRONOUS check. The handles are
    # processed afterwards, and a row can still fail there (unreachable image,
    # bad GTIN checksum, rejected category) with nothing in the response saying
    # so — the upload would report "1500 uploaded" and quietly hold fewer.
    async_errors, async_warnings, async_bad_ids, finished = await _await_batch_handles(
        token, catalog_id, handles)

    logger.info("catalog_batch_upsert catalog=%s rows=%d handles=%d rejected=%d "
                "async_errors=%d async_warnings=%d handles_finished=%s",
                catalog_id, len(requests), len(handles), len(validation),
                len(async_errors), len(async_warnings), finished)
    return {"handles": handles, "validation_status": validation,
            "rows_submitted": len(requests),
            "rows_rejected": len(validation) + len(async_bad_ids),
            "async_errors": async_errors,
            "async_warnings": async_warnings,
            "async_invalid_retailer_ids": sorted(async_bad_ids),
            "async_processing_finished": finished}


# Bounded wait for the async half of /batch. Kept short on purpose: this runs
# inside a chat turn, and an unfinished poll is reported rather than waited out.
_BATCH_STATUS_ATTEMPTS = 4
_BATCH_STATUS_BACKOFF = 3


async def _await_batch_handles(
    token: str, catalog_id: str, handles: list,
) -> tuple[list, list, set, bool]:
    """Poll every handle until Meta says "finished".

    Returns (errors, warnings, invalid_retailer_ids, finished_everything).
    `finished` is False when the budget ran out — the caller reports that rather
    than claiming a clean upload it cannot vouch for.

    WARNINGS ARE THE POINT. Live-probed 2026-08-13 on catalog 2622271711576835:
    four rows, one with a deliberately invalid GTIN check digit and two with
    unfetchable image URLs, produced `errors: []`, `errors_total_count: 0` and
    `ids_of_invalid_requests: []` — every complaint arrived as a WARNING, and the
    rows were created regardless:

        {"message": "Recognised GTIN formats are UPC, EAN, JAN and ISBN…",
         "line": 2, "id": "VX-BPROBE-B"}

    `id` is the retailer_id and `line` is the 1-based request index, so a warning
    names the row a user can actually find in their sheet. The broken images
    raised nothing at all here — image failures surface later as catalog Issues,
    not on the batch. So polling that only reads `errors` would spend its whole
    budget reporting an empty list; the useful signal is this one.

    Warnings never exclude a row: the product exists and can be advertised, it is
    just flagged. Only `errors` / `ids_of_invalid_requests` exclude.
    """
    if not handles:
        return [], [], set(), True

    pending = [str(h) for h in handles if str(h or "").strip()]
    errors: list = []
    warnings: list = []
    bad_ids: set = set()

    for attempt in range(1, _BATCH_STATUS_ATTEMPTS + 1):
        still: list = []
        for handle in pending:
            resp = await check_batch_status(token, catalog_id, handle)
            if "error" in resp:
                # A status read failing is not a row failing — say so and move on.
                logger.warning("catalog batch status catalog=%s handle=%s unreadable: %s",
                               catalog_id, handle, str(resp["error"])[:120])
                continue
            row = (resp.get("data") or [{}])[0]
            if str(row.get("status") or "").lower() != "finished":
                still.append(handle)
                continue
            for err in row.get("errors") or []:
                errors.append({"handle": handle, **(err if isinstance(err, dict) else {"message": err})})
            for warn in row.get("warnings") or []:
                if isinstance(warn, dict):
                    # `id` is the retailer_id; keep it under that name so a caller
                    # can point the user at a row without knowing Meta's spelling.
                    warnings.append({
                        "retailer_id": str(warn.get("id") or ""),
                        "line": warn.get("line"),
                        "message": str(warn.get("message") or ""),
                    })
                else:
                    warnings.append({"retailer_id": "", "line": None, "message": str(warn)})
            for rid in row.get("ids_of_invalid_requests") or []:
                bad_ids.add(str(rid))
        pending = still
        if not pending:
            return errors, warnings, bad_ids, True
        if attempt < _BATCH_STATUS_ATTEMPTS:
            await asyncio.sleep(_BATCH_STATUS_BACKOFF)

    logger.warning("catalog_batch_upsert catalog=%s: %d handle(s) still processing "
                   "after %ds — reporting unconfirmed",
                   catalog_id, len(pending),
                   _BATCH_STATUS_ATTEMPTS * _BATCH_STATUS_BACKOFF)
    return errors, warnings, bad_ids, False


# Bounded retry for the "products not indexed yet" race in create_product_set.
# ~24s total: long enough to cover the indexing lag seen live, short enough that
# a chat turn does not hang on it.
_EMPTY_SET_ATTEMPTS = 5
_EMPTY_SET_BACKOFF = 6


async def create_product_set(
    token: str,
    catalog_id: str,
    name: str,
    retailer_ids: list | None = None,
    filter_spec: dict | None = None,
) -> dict:
    """Create an explicit Product Set on a catalog.

    Needed because the automatic "All Products" set is only eventually
    consistent — live-verified 2026-08-11: a catalog with 2 readable products
    still returned [] from /product_sets after 60s of polling. A flow that
    uploads products and then wants an ad set to promote them cannot wait, so it
    creates its own set here.

    Pass `retailer_ids` to pin the set to exactly the SKUs just uploaded — that
    is deterministic, unlike a broad filter, because the caller already knows
    them. `filter_spec` is the escape hatch for a caller that wants Meta's own
    filter grammar (product_type, brand, …).
    """
    if not str(name or "").strip():
        return _make_error("name is required for a product set",
                           "MISSING_PARAM", "validation")
    if filter_spec is None:
        ids = [str(r).strip() for r in (retailer_ids or []) if str(r).strip()]
        if not ids:
            return _make_error(
                "Pass retailer_ids (the SKUs the set should contain) or an "
                "explicit filter_spec.",
                "MISSING_PARAM", "validation",
            )
        filter_spec = {"retailer_id": {"is_any": ids}}

    # Products uploaded via /batch are indexed asynchronously, and Meta refuses a
    # set that would be empty at the moment of creation:
    #   (#100) subcode 1798130 "We disallow the creation of empty product sets."
    # Live-verified 2026-08-11: creating the set immediately after a successful
    # batch submit failed with 1798130, and the identical call succeeded once the
    # rows were visible on /products.
    #
    # Detected by POLLING rather than by matching that error, because _post
    # collapses Graph errors into _make_error(user_msg, code, type) and drops
    # error_subcode entirely — a subcode check here can never match. Asking
    # /products with the SAME filter is also the precise question: "would this
    # set be empty right now?", and it scales regardless of how many SKUs the
    # filter names.
    ready = await _wait_for_filter_match(token, catalog_id, _index_probe(filter_spec))
    if not ready:
        return _make_error(
            "Meta is still indexing the uploaded products, so the product set "
            "would be empty and is rejected. The products are saved — create "
            "the set again in a minute.",
            "PRODUCTS_NOT_INDEXED",
            "api",
        )

    result = await _post(f"{catalog_id}/product_sets", token, {
        "name": name,
        "filter": json.dumps(filter_spec),
    })
    if "error" not in result:
        logger.info("create_product_set catalog=%s name=%s → %s",
                    catalog_id, name, result.get("id"))
    return result


# How many SKUs the readiness probe names. The poll only has to answer "would a
# set with this filter be empty?", and one visible SKU already answers it — but
# indexing lands row by row, so a handful absorbs per-row lag.
_INDEX_PROBE_SAMPLE = 3


def _index_probe(filter_spec: dict) -> dict:
    """A cheap stand-in for `filter_spec`, for the readiness poll only.

    `create_product_set` pins a set with every uploaded SKU — 1,500 of them today
    and up to max_rows (5,000) in principle. `_wait_for_filter_match` sends its
    filter as a GET QUERY PARAMETER, so polling with the real one means a ~20 KB
    URL now and ~65 KB at the cap, which Graph will refuse. Naming a few SKUs
    instead is constant-size and still sound: the set is filtered on
    `is_any(all SKUs)`, so ANY one of them being visible proves the set is not
    empty. Anything that is not an is_any list is passed through untouched.
    """
    ids = ((filter_spec or {}).get("retailer_id") or {}).get("is_any")
    if not isinstance(ids, list) or len(ids) <= _INDEX_PROBE_SAMPLE:
        return filter_spec
    sample = [ids[0], ids[len(ids) // 2], ids[-1]]
    return {"retailer_id": {"is_any": sample}}


async def _wait_for_filter_match(
    token: str, catalog_id: str, filter_spec: dict,
) -> bool:
    """True once at least one product in the catalog matches `filter_spec`.

    Bounded — returns False rather than blocking a chat turn indefinitely.
    """
    for attempt in range(1, _EMPTY_SET_ATTEMPTS + 1):
        resp = await _get(f"{catalog_id}/products", token, {
            "fields": "retailer_id",
            "filter": json.dumps(filter_spec),
            "limit": "1",
        })
        if resp.get("data"):
            if attempt > 1:
                logger.info("create_product_set catalog=%s: products indexed after "
                            "%d poll(s)", catalog_id, attempt)
            return True
        if attempt < _EMPTY_SET_ATTEMPTS:
            logger.info("create_product_set catalog=%s: no product matches the filter "
                        "yet, waiting %ss (poll %d/%d)",
                        catalog_id, _EMPTY_SET_BACKOFF, attempt, _EMPTY_SET_ATTEMPTS)
            await asyncio.sleep(_EMPTY_SET_BACKOFF)
    return False


async def check_batch_status(token: str, catalog_id: str, handle: str) -> dict:
    """Status of an async catalog batch submission.

    Live-verified shape: {"data": [{"handle", "status", "errors_total_count",
    "errors", "warnings", "ids_of_invalid_requests"}]} with status "finished"
    once processing completes.
    """
    if not str(handle or "").strip():
        return _make_error("handle is required", "MISSING_PARAM", "validation")
    return await _get(
        f"{catalog_id}/check_batch_request_status", token, {"handle": handle},
    )


async def create_catalog_from_feed(
    token: str,
    account_id: str,
    name: str,
    products: list,
    vertical: str = "commerce",
    product_set_name: str | None = None,
) -> dict:
    """Build a usable Product Catalog in one call: catalog → products → set.

    These three Graph calls are ONE logical create, not a create plus optional
    follow-ups: a catalog with no products cannot run an ad, and products with
    no product set cannot be promoted (the automatic "All Products" set is only
    eventually consistent — see create_product_set). Composing them here keeps
    the ordering, the indexing wait and the SKU hand-off inside this service, so
    the caller needs a single create_tool and no orchestration.

    Partial outcomes are reported rather than hidden. If the catalog is created
    but a later step fails, the ids that DO exist come back alongside the error —
    stranding a user with an invisible half-built catalog would be worse than a
    noisy success.
    """
    if not isinstance(products, list) or not products:
        return _make_error("products must be a non-empty list of rows",
                           "MISSING_PARAM", "validation")

    created = await create_catalog(token, account_id, name, vertical)
    if "error" in created:
        return created
    catalog_id = created.get("id")
    business_id = created.get("business_id")

    upload = await catalog_batch_upsert(token, catalog_id, products)
    if "error" in upload:
        return {"error": upload["error"], "catalog_id": catalog_id,
                "business_id": business_id, "step_failed": "upload_products"}

    rejected = upload.get("validation_status") or []
    # Rows Meta failed AFTER accepting them (async) are just as dead as the ones
    # it refused up front — keep both out of the product set.
    failed_ids = {str(v.get("retailer_id")) for v in rejected}
    failed_ids |= {str(x) for x in (upload.get("async_invalid_retailer_ids") or [])}
    accepted = [
        str(p.get("retailer_id")).strip()
        for p in products
        if str(p.get("retailer_id") or "").strip()
        and str(p.get("retailer_id")).strip() not in failed_ids
    ]
    if not accepted:
        return {
            "error": {
                "message": ("Every row was rejected by Meta, so the catalog has "
                            "no products. See rejected_rows for the reason on each."),
                "code": "ALL_ROWS_REJECTED",
                "type": "validation",
            },
            "catalog_id": catalog_id, "business_id": business_id,
            "rejected_rows": rejected, "step_failed": "upload_products",
        }

    set_name = str(product_set_name or "").strip() or f"{name} — All Uploaded"
    pset = await create_product_set(token, catalog_id, set_name, accepted)
    warnings: list = []
    if "error" in pset:
        # NOT fatal. The catalog and its products are real, and the CATALOG id is
        # the only thing the campaign needs (promoted_object.product_catalog_id).
        # A product set is not wanted until the ad set, by which time Meta has
        # long finished indexing and tool(product_set) lists it.
        #
        # Failing here instead cost the caller both halves: the campaign was not
        # created, and the catalog was left orphaned with no way for a retry to
        # reuse it — a retry simply built a SECOND catalog. Returning the id and
        # a warning turns the worst outcome into a late, recoverable one.
        warnings.append({
            "step": "create_product_set",
            "message": str((pset.get("error") or {}).get("message") or pset["error"]),
            "effect": ("The catalog and its products were created. The product set "
                       "was not — pick or create one at the ad set step, where the "
                       "product-set list is read fresh."),
        })
        logger.warning("create_catalog_from_feed catalog=%s: product set skipped (%s)",
                       catalog_id, warnings[-1]["message"][:160])

    logger.info("create_catalog_from_feed account=%s catalog=%s set=%s "
                "uploaded=%d rejected=%d",
                account_id, catalog_id, pset.get("id"),
                len(accepted), len(rejected))
    if not upload.get("async_processing_finished", True):
        warnings.append({
            "step": "upload_products",
            "message": "Meta was still processing part of the upload when we stopped waiting.",
            "effect": ("Rows already accepted are safe. If any failed after that "
                       "point they are not counted here — re-check the catalog if "
                       "the product count looks short."),
        })

    return {
        "id": catalog_id,                 # the catalog is the created entity
        "catalog_id": catalog_id,
        "business_id": business_id,
        "product_set_id": pset.get("id"),
        "product_set_name": set_name if pset.get("id") else None,
        "rows_uploaded": len(accepted),
        "rows_rejected": len(failed_ids),
        "rejected_rows": rejected,
        "async_errors": upload.get("async_errors") or [],
        # Rows Meta created but flagged — invalid GTIN, missing description, …
        # Each names its retailer_id, so the user can find the row in their sheet.
        "async_warnings": upload.get("async_warnings") or [],
        "async_invalid_retailer_ids": upload.get("async_invalid_retailer_ids") or [],
        "handles": upload.get("handles") or [],
        "warnings": warnings,
        "confirmation_link": (
            f"https://business.facebook.com/commerce/catalogs/{catalog_id}/products"
        ),
    }


async def list_apps(token: str, account_id: str) -> dict:
    """Apps this ad account can promote (id + name).

    `advertisable_applications`, not `applications` — the wider edge, and the
    app equivalent of `adspixels`: live 2026-08-14 it returned 15 rows on
    act_309731957 where `{account}/applications` returned 1.
    """
    if account_id and not str(account_id).startswith("act_"):
        account_id = f"act_{account_id}"
    return await _get_all(f"{account_id}/advertisable_applications", token,
                          {"fields": "id,name,object_store_urls"})


async def get_app(token: str, application_id: str) -> dict:
    """One app's id, name and store links, read off the app itself.

    Not via `advertisable_applications`: an app shared through a partnership is
    promotable without being listed there — live 2026-10-23, Grofers
    (755529297854717) ran on a Website and app ad set of act_389064152272022
    while that account's list held only two other apps — yet the app node still
    answers with its `object_store_urls`.
    """
    return await _get(str(application_id), token,
                      {"fields": "id,name,object_store_urls"})


async def search_ad_locales(token: str, query: str, limit: int = 25) -> dict:
    """Meta ad LOCALES matching a typed language name (`/search?type=adlocale`).

    targeting.locales takes locale KEYS (ints) — "English (US)" is 6 — so a
    typed language name has to be looked up, exactly like a geo name does.
    """
    return await _get("search", token,
                      {"type": "adlocale", "q": query, "limit": limit})


async def get_account_pages(token: str, account_id: str) -> dict:
    """Return Facebook Pages and Instagram business accounts linked to the user.

    Paged: tool(page) matches an ad's page_id against this list and deps.py
    checks availability from it, so a user administering more Pages than one
    Graph page holds would have real Pages reported missing (see _get_all).
    """
    if account_id == "me":
        return await _get_all(
            ME_ACCOUNTS_PATH,
            token,
            {"fields": "id,name,category,fan_count,verification_status,link"},
        )
    fb_pages = await _get_all(
        ME_ACCOUNTS_PATH,
        token,
        {"fields": "id,name,category,fan_count,verification_status,link"},
    )
    ig_raw = await _get_all(
        ME_ACCOUNTS_PATH,
        token,
        {"fields": "id,name,instagram_business_account"},
    )
    # me/accounts returns Facebook page objects; instagram_business_account.id is the
    # actual Instagram business account ID. Top-level id is the FB page, NOT Instagram.
    ig_accounts = []
    for page in ig_raw.get("data", []):
        iba = page.get("instagram_business_account")
        if iba and "id" in iba:
            ig_accounts.append({
                "id": iba["id"],              # Instagram business account ID
                "facebook_page_id": page["id"],
                "name": page.get("name", ""),
            })
    return {
        "facebook_pages": fb_pages.get("data", []),
        "instagram_accounts": ig_accounts,
    }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _validate_numeric_ids(ids: list[str], label: str) -> str | None:
    """Return an error message if any ID is non-numeric (i.e. a name was passed), else None."""
    invalid = [i for i in ids if not str(i).strip().lstrip("-").isdigit()]
    if invalid:
        return (
            f"Invalid {label}(s): {invalid}. "
            f"Meta {label}s must be numeric IDs, not names. "
            f"Call tool `meta_get_campaigns` or `meta_get_adsets` first to look up the correct numeric ID."
        )
    return None


def _check_breakdowns(value: str | None, allowed: frozenset, label: str) -> dict | None:
    """None when every comma-joined part of `value` is in `allowed`, else an error.

    Meta accepts comma-joined breakdowns ("publisher_platform,platform_position"),
    so each part is checked on its own. Runs before any URL is built, so a value
    like "age&pretty=1" is refused here instead of reaching Meta as a second
    query parameter. The error names the allowed values so the agent can retry.
    """
    if not value:
        return None
    bad = [p for p in (s.strip() for s in str(value).split(",")) if p not in allowed]
    if bad:
        return _make_error(f"Invalid {label}: {bad}. Allowed: {', '.join(sorted(allowed))}",
                           "INVALID_PARAM", "validation")
    return None


# ---------------------------------------------------------------------------
# Campaigns
# ---------------------------------------------------------------------------

def _norm_name(value: Any) -> str:
    return " ".join(str(value or "").split()).casefold()


async def _match_by_name(query_fn, name_filter: str, scan_all_fn=None) -> dict:
    """Resolve a name_filter to matching records, robust to multi-name inputs.

    ``query_fn(operator, value)`` runs one server-side Graph query with the given
    filtering operator ("EQUAL"/"CONTAIN") applied to ``value``. Generic across
    campaigns / ad sets / ads — each caller supplies its own closure.

    Resolution order (deterministic, no LLM involvement):
      1. Try the literal ``name_filter`` string EXACT, then CONTAIN. This preserves
         names that legitimately contain commas and is a cheap single/two-call path.
      2. Only if both come back empty *and* the string contains a comma, treat it as
         a list of names: split, and for each name run EXACT→CONTAIN, then union the
         matches (deduped by id). Each per-name query is server-side, so it scans the
         whole account — not just the first page.
    """
    result = await query_fn("EQUAL", name_filter)
    if result.get("data"):
        return result
    result = await query_fn("CONTAIN", name_filter)
    if result.get("data"):
        return result

    # Meta's server-side CONTAIN is case-sensitive. Try case variations:
    if name_filter != name_filter.lower():
        r = await query_fn("CONTAIN", name_filter.lower())
        if r.get("data"):
            return r
    if name_filter != name_filter.title():
        r = await query_fn("CONTAIN", name_filter.title())
        if r.get("data"):
            return r
    if name_filter != name_filter.upper():
        r = await query_fn("CONTAIN", name_filter.upper())
        if r.get("data"):
            return r

    if "," in name_filter:
        names = [n.strip() for n in name_filter.split(",") if n.strip()]
        merged: dict[str, dict] = {}
        last = result
        for name in names:
            r = await query_fn("EQUAL", name)
            if not (r.get("data") or []):
                r = await query_fn("CONTAIN", name)
            for row in (r.get("data") or []):
                rid = row.get("id")
                if rid:
                    merged[rid] = row
            last = r
        if merged:
            out = dict(last)
            out["data"] = list(merged.values())
            out["next_cursor"] = None
            return out

    # Final fallback: fetch without server-side name filter and perform
    # a case-insensitive substring match in Python so casing differences never fail.
    # ``scan_all_fn`` (when the caller has one) reads EVERY page of the edge —
    # query_fn(None) returns only the first page, so on a large account (6,000
    # campaigns) a name past page 1 was reported as not found.
    try:
        raw = await (scan_all_fn() if scan_all_fn else query_fn(None))
        # Whitespace/case collapsed on both sides: "Governance  Test" (two spaces)
        # never matched "Governance Test".
        q_norm = _norm_name(name_filter)
        matched = [
            row for row in (raw.get("data") or [])
            if isinstance(row, dict) and q_norm in _norm_name(row.get("name", ""))
        ]
        if matched:
            out = dict(raw)
            out["data"] = matched
            out["next_cursor"] = None
            return out
    except Exception:
        pass

    return result


def _cap_rows(res: Any, max_rows: int | None) -> Any:
    """Apply a caller-stated total to a merged result (name_filter union can
    exceed it), flagging `has_more` so the cut is never silent."""
    if max_rows is None or not isinstance(res, dict) or res.get("error"):
        return res
    data = res.get("data") or []
    if len(data) > max_rows:
        res["data"] = data[:max_rows]
        res["has_more"] = True
    return res


def _with_field(fields_str: str, field_name: str) -> str:
    """Return `fields_str` with `field_name` appended if not already present.

    Used to guarantee a parent-id field (e.g. account_id) is always requested
    from the Graph API, even when a caller supplies a custom `fields` override
    (e.g. the QC tree fetch's lighter field set) that wouldn't otherwise
    include it. Plain substring check rather than a comma-split — some of
    these fields strings have nested braces with their own commas (e.g.
    "creative{id,name,body,title,image_url}"), which a naive split would
    corrupt.
    """
    if field_name in fields_str:
        return fields_str
    return f"{fields_str},{field_name}"


async def get_campaigns(
    token: str,
    account_id: str,
    limit: int,
    status_filter: str | list | None = None,
    after: str | None = None,
    name_filter: str | None = None,
    fields: str | None = None,
    max_rows: int | None = None,
) -> dict:
    params: dict = {
        # Optional `fields` override; defaults to the existing heavy set so other
        # callers are unaffected. QC tree fetch passes a light set.
        "fields": fields or (
            "id,name,status,effective_status,objective,daily_budget,lifetime_budget,"
            "start_time,stop_time,created_time,updated_time,bid_strategy"
        ),
        "limit": limit,
    }
    if status_filter:
        # Accept either a single string or a list of statuses
        statuses = status_filter if isinstance(status_filter, list) else [status_filter]
        params["effective_status"] = json.dumps(statuses)
    if after:
        params["after"] = after

    async def _query(operator: str | None, value: str | None = None):
        p = dict(params)
        if operator and value:
            # Server-side match (Meta filtering API) so we don't fetch every campaign
            # and match in the model — mirrors Google's name_filter.
            p["filtering"] = json.dumps([{"field": "name", "operator": operator, "value": value}])
            # The edge hides DELETED/ARCHIVED unless asked: a deleted campaign that
            # still has spend in insights was reported "not found" by name.
            p.setdefault("effective_status", json.dumps(
                ["ACTIVE", "PAUSED", "DELETED", "ARCHIVED", "IN_PROCESS", "WITH_ISSUES"]))
        # Whole edge (from `after` when given) — `limit` is the page size, not a
        # cap. Applies to name_filter queries too: a CONTAIN match can span pages.
        res = await _drain(await _get(f"{account_id}/campaigns", token, p), token, max_rows=max_rows)
        if isinstance(res, dict) and not res.get("error"):
            res["next_cursor"] = None
        return res

    async def _scan_all():
        p = {k: v for k, v in params.items() if k not in ("limit", "after")}
        return await _get_all(f"{account_id}/campaigns", token, p, page_size=500)

    if not name_filter:
        res = await _query(None)
    else:
        res = _cap_rows(await _match_by_name(_query, name_filter, scan_all_fn=_scan_all), max_rows)
    # Parent-id stamping: account_id is already known here (it's the endpoint
    # root, {account_id}/campaigns) but was never echoed onto each row — the
    # single-record get_campaign_details/bulk_get_campaign_details already
    # include it, so this was an inconsistency, not a Graph API limitation.
    # Stamped in Python (not via `fields=`) so it's guaranteed correct even
    # when a caller overrides `fields` with a lighter set (e.g. QC tree fetch).
    for row in res.get("data") or []:
        if isinstance(row, dict):
            row["account_id"] = account_id
    return res


async def get_campaign_details(token: str, campaign_id: str) -> dict:
    return await _get(
        campaign_id,
        token,
        {
            "fields": (
                "id,name,status,effective_status,objective,daily_budget,lifetime_budget,"
                "start_time,stop_time,bid_strategy,special_ad_categories,spend_cap,"
                "buying_type,budget_rebalance_flag,created_time,updated_time,account_id,"
                "smart_promotion_type"
            )
        },
    )

async def get_campaigns_budget(token: str, campaign_ids: list[str]) -> dict:
    """Fetch budget type and value for one or more campaigns in a single batch API call."""
    good, bad = _split_numeric_ids(campaign_ids, "campaign_id")
    invalid = {b["campaign_id"]: b for b in bad}
    data = await _read_budget_rows(
        token, good, "id,name,status,daily_budget,lifetime_budget") if good else {}
    if "error" in data:
        return data

    campaigns = []
    for cid in campaign_ids:
        if cid in invalid:
            campaigns.append(invalid[cid])
            continue
        entry = data.get(str(cid).strip())
        if not entry or "error" in entry:
            campaigns.append({"campaign_id": cid, "error": "not found"})
            continue
        daily = entry.get("daily_budget")
        lifetime = entry.get("lifetime_budget")
        if lifetime:
            budget_type = "lifetime"
            budget_value = int(lifetime)
        elif daily:
            budget_type = "daily"
            budget_value = int(daily)
        else:
            budget_type = "unknown"
            budget_value = None
        campaigns.append({
            "campaign_id": cid,
            "name": entry.get("name"),
            "status": entry.get("status"),
            "budget_type": budget_type,
            "budget_value": budget_value,
        })

    return {"campaigns": campaigns}


async def _batch_read(token: str, ids: list, fields: str,
                      core_fields: str) -> dict:
    """Batch-read `ids` with `fields`, falling back to `core_fields` per object.

    Meta rejects a whole sub-request when ONE field name is not readable for
    that object — "(#100) Tried accessing nonexisting field" — and the reply is
    an error instead of the object. That is the right behaviour for a typo, but
    a poor one here: several of the fields the bulk sheet needs are conditional
    (promoted_object only exists on some destinations, is_dynamic_creative and
    asset_feed_spec only on some ad sets and creatives), so one absent field
    would blank an otherwise perfectly readable campaign.

    So the rich read is attempted first and only the objects it could not answer
    are re-read with the core set. Costs a second batch when something is
    missing, nothing when everything is fine, and never returns less than the
    old field list did.
    """
    def _run(id_list: list, field_spec: str):
        return [{"method": "GET", "relative_url": f"{i}?fields={field_spec}"}
                for i in id_list]

    raw = await _batch(token, _run(ids, fields))
    out: dict = {}
    retry: list = []
    for i, r in zip(ids, raw):
        if r["code"] == 200:
            out[i] = json.loads(r["body"])
        else:
            retry.append(i)

    if retry and core_fields != fields:
        logger.info("bulk read: %d/%d object(s) rejected the full field set — "
                    "re-reading those with the core fields: %s", len(retry), len(ids), retry)
        raw2 = await _batch(token, _run(retry, core_fields))
        for i, r in zip(retry, raw2):
            out[i] = (json.loads(r["body"]) if r["code"] == 200
                      else {"error": json.loads(r["body"])})
    else:
        for i, r in zip(ids, raw):
            if r["code"] != 200:
                out[i] = {"error": json.loads(r["body"])}
    return out


async def _read_budget_rows(token: str, ids: list, fields: str) -> dict:
    """Budget rows keyed by id, read through the batch endpoint in chunks.

    Replaces the root `?ids=` read, which Meta removes on 27 Oct 2026 across all
    versions. _batch does not chunk, so this does. Batch reports failures per
    object, so an inaccessible id comes back as {"error": ...} in its own slot.
    Only when EVERY id failed (bad token, missing permission) is it returned as
    one top-level error, as the `?ids=` form did, rather than as N
    indistinguishable "not found" rows. Ids that simply do not exist stay per-id
    "not found" even when all of them fail (14zf25zk85c: two made-up ids failed
    the whole lookup).
    """
    rows: dict = {}
    for start in range(0, len(ids), META_BATCH_LIMIT):
        rows.update(await _batch_read(token, ids[start:start + META_BATCH_LIMIT],
                                      fields, fields))
    if ids and all("error" in (rows.get(i) or {"error": None}) for i in ids):
        errs = [_innermost_error(rows.get(i) or {}) for i in ids]
        if not all(_is_missing_object(e) for e in errs):
            err = errs[0]
            return _make_error(err.get("message") or str(err.get("error") or err),
                               str(err.get("code") or ""), "api", err.get("error_subcode"))
    return rows


def _innermost_error(row: dict) -> dict:
    """Meta's own error dict — _batch nests a call-level error several levels deep."""
    err = row if isinstance(row, dict) else {}
    while isinstance(err.get("error"), dict):
        err = err["error"]
    return err


def _is_missing_object(err: dict) -> bool:
    """Graph's "Object with ID '…' does not exist" (#100, subcode 33) — a wrong id,
    not a token or permission failure."""
    if str(err.get("code")) == "100" and str(err.get("error_subcode")) == "33":
        return True
    return "does not exist" in str(err.get("message") or "").lower()


def _split_numeric_ids(ids: list, label: str) -> tuple[list[str], list[dict]]:
    """(numeric ids to read, per-id error rows for the rest) — a malformed id is
    reported on its own row instead of failing the whole multi-id lookup."""
    good = [str(i).strip() for i in ids if str(i).strip().lstrip("-").isdigit()]
    bad = [{label: i, "error": f"invalid {label} — Meta {label}s are numeric ids, not names"}
           for i in ids if not str(i).strip().lstrip("-").isdigit()]
    return good, bad


async def bulk_get_campaign_details(token: str, campaign_ids: list) -> dict:
    fields = (
        "id,name,status,objective,daily_budget,lifetime_budget,"
        "start_time,stop_time,bid_strategy,special_ad_categories,"
        "buying_type,created_time,updated_time,account_id,"
        # Read-back for the bulk sheet: promoted_object carries a catalog
        # campaign's product catalog, and budget sharing is campaign-level.
        # special_ad_category_country is the countries a special-ad-category
        # campaign's rules apply to (compile_meta.py: emit special_ad_category
        # _country, skippable, defaults to the ad account's own country) —
        # without it, a copied special-ad-category campaign always falls back
        # to that default instead of the original's actual countries.
        "promoted_object,is_adset_budget_sharing_enabled,"
        "special_ad_category_country,"
        # The campaign spending limit — a copy dropped it without this.
        "spend_cap"
    )
    core = ("id,name,status,objective,daily_budget,lifetime_budget,"
            "start_time,stop_time,bid_strategy,special_ad_categories,"
            "buying_type,created_time,updated_time,account_id")
    return await _batch_read(token, list(campaign_ids), fields, core)


async def create_campaign(
    token: str,
    account_id: str,
    name: str,
    objective: str,
    status: str = "PAUSED",
    special_ad_categories: list | None = None,
    daily_budget: int | None = None,
    lifetime_budget: int | None = None,
    bid_strategy: str | None = None,
    is_adset_budget_sharing_enabled: bool = False,
    buying_type: str | None = None,
    start_time: str | None = None,
    stop_time: str | None = None,
    spend_cap: int | None = None,
    pacing_type: list | None = None,
    promoted_object: dict | None = None,
) -> dict:
    ikey = _idempotency_key(account_id, name, objective)
    logger.info("create_campaign idempotency_key=%s account=%s name=%s", ikey, account_id, name)
    data: dict = {
        "name": name,
        "objective": objective,
        "status": status,
        "special_ad_categories": json.dumps(special_ad_categories or []),
    }
    # Advantage+ catalog ads (Dynamic Product Ads): the catalog is attached HERE,
    # on the campaign — not the ad set. Live-verified 2026-07 (real ad
    # 120253579843860166): promoted_object={"product_catalog_id": ...}.
    # A Collaborative Ads catalog segment shared by a retailer goes in the same field.
    if promoted_object:
        data["promoted_object"] = json.dumps(promoted_object)
    # buying_type: AUCTION (default at Meta's end) or RESERVED (Reach &
    # Frequency, requires account allowlisting + a scheduled flight window).
    # Immutable after create.
    if buying_type:
        data["buying_type"] = buying_type
    # start_time / stop_time — required when buying_type=RESERVED, optional
    # otherwise. ISO 8601 strings (e.g. "2026-06-01T00:00:00+0000"); a value
    # arriving without an offset means the ad account's clock (see _qualify_time).
    if start_time:
        data["start_time"] = await _qualify_time(token, account_id, start_time)
    if stop_time:
        data["stop_time"] = await _qualify_time(token, account_id, stop_time)
    # Send is_adset_budget_sharing_enabled (True or False). Meta REQUIRES it when
    # there is no campaign budget: "You must specify True or False in
    # is_adset_budget_sharing_enabled if you are not using campaign budget."
    # bid_strategy is omitted whenever this is off (see below), so a bare `false`
    # reads as a clean ABO signal.
    # EXCEPTION — RESERVED (Reach & Frequency) buying type ONLY: ad-set budget
    # sharing is not available there and Meta REJECTS the field ("You cannot
    # specify is_adset_budget_sharing_enabled on reserved buying type campaign"),
    # so omit it for RESERVED. AUCTION (and the default, unset buying_type) is
    # unaffected — it still always sends the flag exactly as before.
    if (buying_type or "").strip().upper() != "RESERVED":
        data["is_adset_budget_sharing_enabled"] = bool(is_adset_budget_sharing_enabled)
    if daily_budget is not None:
        data["daily_budget"] = str(daily_budget)
    if lifetime_budget is not None:
        data["lifetime_budget"] = str(lifetime_budget)
    # bid_strategy belongs on the CAMPAIGN when EITHER a campaign budget is present
    # (CBO) OR ad-set budget sharing is enabled. Meta requires a campaign
    # bid_strategy alongside is_adset_budget_sharing_enabled=true (subcode 4834005),
    # and that flag is set at campaign-create time before any ad set exists — so
    # the strategy has to sit on the campaign. The form collects it in both cases
    # (see the rulebook's campaign bid_strategy applies_at), so no default here.
    #   • CBO (daily/lifetime budget present) → send bid_strategy on the campaign.
    #   • ABO + sharing on                     → send it (else 4834005).
    #   • Pure ABO, sharing off                → omit; the bid strategy lives on the
    #     ad sets, and a campaign-level one there makes Meta read the request as
    #     campaign-level bid config.
    if bid_strategy and (daily_budget is not None or lifetime_budget is not None
                         or is_adset_budget_sharing_enabled):
        data["bid_strategy"] = bid_strategy
    # Campaign spending limit — a lifetime ceiling on total spend, separate from
    # the daily/lifetime budget. Minor units, like every other Meta amount.
    if spend_cap is not None:
        data["spend_cap"] = str(spend_cap)
    # Ad scheduling under a campaign budget: day_parting sits on the CAMPAIGN,
    # and only at create — Meta refuses it on an existing campaign ("Cannot edit
    # campaign day_parting … after it has been created"), live 2026-10-08.
    if pacing_type:
        data["pacing_type"] = json.dumps(pacing_type)
    return await _post(f"{account_id}/campaigns", token, data)


async def update_campaign(
    token: str,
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
    data: dict = {}
    if name:
        data["name"] = name
    if status:
        data["status"] = status
    if objective:
        data["objective"] = objective
    if special_ad_categories is not None:
        data["special_ad_categories"] = json.dumps(special_ad_categories)
    if daily_budget is not None:
        data["daily_budget"] = str(daily_budget)
    if lifetime_budget is not None:
        data["lifetime_budget"] = str(lifetime_budget)
    if bid_strategy:
        data["bid_strategy"] = bid_strategy
    # Times mean the ad account's clock (see _qualify_time). No account_id on
    # this path, so resolve it from the campaign — but only when there is an
    # unqualified time to stamp, so an ordinary rename costs no extra call.
    if _needs_account_tz(start_time) or _needs_account_tz(end_time):
        _acct = await _account_id_for_campaign(token, campaign_id)
        start_time = await _qualify_time(token, _acct, start_time)
        end_time = await _qualify_time(token, _acct, end_time)
    if start_time:
        data["start_time"] = start_time
    if end_time:
        data["end_time"] = end_time
    if not data:
        return {"error": NO_UPDATE_FIELDS}
    return await _post(campaign_id, token, data)


# ---------------------------------------------------------------------------
# Ad Sets
# ---------------------------------------------------------------------------

async def get_adsets(
    token: str,
    limit: int,
    account_id: str | None = None,
    campaign_id: str | None = None,
    after: str | None = None,
    name_filter: str | None = None,
    status_filter: str | list | None = None,
    fields: str | None = None,
    max_rows: int | None = None,
) -> dict:
    endpoint = f"{campaign_id}/adsets" if campaign_id else f"{account_id}/adsets"
    # Grandparent id: when queried by campaign_id (not account_id), the caller's
    # own account_id argument is None, so it can't just be stamped in Python the
    # way get_campaigns/get_ads do — request it from Meta directly instead.
    # _with_field guarantees it survives even when a caller overrides `fields`
    # with a lighter set (e.g. QC's tree fetch below).
    params: dict = {
        # `fields` is optional: when a caller doesn't pass it we use the exact
        # same heavy default as before (no behaviour change for existing
        # callers). The QC tree fetch overrides it with a light set, because the
        # heavy default — `targeting` especially — blows Meta's response-size
        # cap at high limits.
        "fields": _with_field(fields or (
            "id,name,status,effective_status,daily_budget,lifetime_budget,targeting,"
            "optimization_goal,billing_event,start_time,end_time,"
            "bid_amount,bid_strategy,campaign_id,campaign{id,name,buying_type}"
        ), "account_id"),
        "limit": limit,
    }
    if status_filter:
        statuses = status_filter if isinstance(status_filter, list) else [status_filter]
        params["effective_status"] = json.dumps(statuses)
    if after:
        params["after"] = after

    async def _query(operator: str | None, value: str | None = None):
        p = dict(params)
        if operator and value:
            p["filtering"] = json.dumps([{"field": "name", "operator": operator, "value": value}])
        # Whole edge (from `after` when given) — see get_campaigns.
        res = await _drain(await _get(endpoint, token, p), token, max_rows=max_rows)
        if isinstance(res, dict) and not res.get("error"):
            res["next_cursor"] = None
        return res

    if not name_filter:
        return await _query(None)
    return _cap_rows(await _match_by_name(_query, name_filter), max_rows)


async def get_adset_details(token: str, adset_id: str) -> dict:
    return await _get(
        adset_id,
        token,
        {
            # account_id: grandparent — only adset_id is available as an argument
            # here, so it has to come from the Graph API response itself rather
            # than being stamped in Python.
            "fields": (
                "id,name,status,effective_status,campaign_id,account_id,daily_budget,lifetime_budget,"
                "targeting,optimization_goal,billing_event,bid_amount,"
                "bid_strategy,start_time,end_time,created_time,updated_time,"
                "frequency_control_specs,destination_type,promoted_object,"
                "adset_schedule,attribution_spec,targeting_optimization_types"
            )
        },
    )


async def get_rf_prediction_details(token: str, rf_prediction_id: str) -> dict:
    """Read an existing Reach & Frequency prediction/reservation.

    Lets a user attach a reservation id created in a previous session or in Ads
    Manager: we read back the exact reserved `target_spec` + flight +
    destination so the ad set we build matches the reservation (Meta rejects a
    mismatch). `reservation_status` tells the caller whether the id is still an
    unreserved quote (0) or already booked (non-zero), so it can decide whether
    to POST action=reserve or attach the id directly.
    """
    # NOTE: `start_time`, `stop_time` AND `destination_ids` are CREATE-only params
    # on a prediction — NOT readable (Meta: "(#100) Tried accessing nonexisting
    # field (...)"). Only id/status/reservation_status/target_spec are readable.
    # The caller takes the flight from the campaign (which the reservation was
    # booked against) and the Page from the session context.
    return await _get(
        rf_prediction_id,
        token,
        {"fields": "id,status,reservation_status,target_spec"},
    )


async def get_adsets_budget(token: str, adset_ids: list[str]) -> dict:
    """Fetch budget type and value for one or more adsets in a single batch API call."""
    good, bad = _split_numeric_ids(adset_ids, "adset_id")
    invalid = {b["adset_id"]: b for b in bad}
    data = await _read_budget_rows(
        token, good,
        "id,name,status,campaign_id,account_id,daily_budget,lifetime_budget") if good else {}
    if "error" in data:
        return data

    adsets = []
    for aid in adset_ids:
        if aid in invalid:
            adsets.append(invalid[aid])
            continue
        entry = data.get(str(aid).strip())
        if not entry or "error" in entry:
            adsets.append({"adset_id": aid, "error": "not found"})
            continue
        daily = entry.get("daily_budget")
        lifetime = entry.get("lifetime_budget")
        if lifetime:
            budget_type = "lifetime"
            budget_value = int(lifetime)
        elif daily:
            budget_type = "daily"
            budget_value = int(daily)
        else:
            budget_type = "unknown"
            budget_value = None
        adsets.append({
            "adset_id": aid,
            "name": entry.get("name"),
            "status": entry.get("status"),
            "campaign_id": entry.get("campaign_id"),
            # account_id: this tool hand-builds its own output dict rather than
            # passing the Graph API row through, so the field must be copied
            # explicitly even though it's now requested above.
            "account_id": entry.get("account_id"),
            "budget_type": budget_type,
            "budget_value": budget_value,
        })

    return {"adsets": adsets}


async def bulk_get_adset_details(token: str, adset_ids: list) -> dict:
    fields = (
        "id,name,status,campaign_id,account_id,daily_budget,lifetime_budget,"
        "targeting,optimization_goal,billing_event,bid_amount,"
        "bid_strategy,start_time,end_time,created_time,updated_time,"
        "frequency_control_specs,destination_type,"
        # promoted_object IS the destination (pixel + event, page, app, product
        # set) — without it a read-back cannot tell a Website ad set from a
        # Messenger one. is_dynamic_creative decides whether the row is DCO.
        "promoted_object,is_dynamic_creative,"
        # Parity with get_adset_details (QC reads all four).
        "effective_status,attribution_spec,adset_schedule,targeting_optimization_types,"
        # Ad set spend limits — the sheet has a column for each, and a copy
        # dropped all four without these.
        "daily_min_spend_target,daily_spend_cap,lifetime_min_spend_target,lifetime_spend_cap,"
        # Attribution model (Standard / Incremental) and the customer lifecycle
        # goal (Broad / Acquire new, with its exclusion audiences).
        "is_incremental_attribution_enabled,ad_set_goal"
    )
    core = ("id,name,status,effective_status,campaign_id,account_id,daily_budget,lifetime_budget,"
            "targeting,optimization_goal,billing_event,bid_amount,"
            "bid_strategy,start_time,end_time,created_time,updated_time,"
            "frequency_control_specs,destination_type")
    return await _batch_read(token, list(adset_ids), fields, core)


# How far ahead "now" is put when a flight has to start immediately, so the
# instant is still in the future by the time Meta reads it.
_START_NOW_LEAD = timedelta(minutes=5)


def _start_now_if_past(start_time: str | None) -> str | None:
    """A BLANK start → now (+ a short lead), else unchanged.

    For target frequency only: its prediction is priced from the flight, so it
    needs a real start, and a blank one means "start when published" anyway.
    A start that is set — even one already in the past — is sent as given: a
    copy carries the original's date as-is (2026-10-24), and Meta's own answer
    to a past start is the right message for the user, not a silent change.
    """
    if start_time:
        return start_time
    return (datetime.now(tz=timezone.utc) + _START_NOW_LEAD).strftime("%Y-%m-%dT%H:%M:%S%z")


async def _target_frequency_prediction(
    token: str,
    account_id: str,
    *,
    campaign_id: str,
    targeting: dict | None,
    spec: dict,
    optimization_goal: str | None,
    start_time: str | None,
    end_time: str | None,
    daily_budget: str | None,
    lifetime_budget: str | None,
) -> str | dict | None:
    """Quote and reserve a prediction so an AUCTION ad set can take a TARGET
    frequency. Returns the reserved id, or an error dict naming what is missing.

    The objective comes from the campaign rather than an argument: target
    frequency is only accepted on the ODAX Awareness / Engagement objectives, and
    the ad set is not told which one its campaign uses.
    """
    missing = [n for n, v in (("targeting", targeting),
                              ("a flight window (start and end time)",
                               start_time and end_time),
                              ("a budget", daily_budget or lifetime_budget)) if not v]
    if missing:
        return _make_error(
            "target frequency needs " + ", ".join(missing)
            + " — Meta prices the prediction from them",
            "TARGET_FREQUENCY_INCOMPLETE", "validation")

    camp = await get_campaign_details(token, campaign_id)
    objective = (camp or {}).get("objective") if isinstance(camp, dict) else None
    if not objective:
        return _make_error(
            f"could not read the objective off campaign {campaign_id}, which the "
            "frequency prediction has to be quoted against",
            "TARGET_FREQUENCY_NO_OBJECTIVE", "internal")

    def _epoch(value: Any) -> int:
        # Meta writes the offset WITHOUT a colon ("2026-10-20T09:00:00+0530");
        # fromisoformat wants "+05:30" until 3.11, so normalise before parsing.
        s = str(value).strip().replace("Z", "+00:00")
        s = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", s)
        return int(datetime.fromisoformat(s).timestamp())

    try:
        start, stop = _epoch(start_time), _epoch(end_time)
    except (TypeError, ValueError) as exc:
        return _make_error(
            f"could not read the flight window for the frequency prediction: {exc}",
            "TARGET_FREQUENCY_BAD_DATES", "validation")

    # Meta prices a prediction on the whole flight, so a daily budget is
    # multiplied out across it.
    def _flight_budget(lifetime: Any, daily: Any, begins: int, ends: int) -> int | None:
        if lifetime:
            return int(lifetime)
        if not daily:
            return None
        days = max(1, round((ends - begins) / 86400))
        return int(daily) * days

    quote = await create_rf_prediction(
        token, account_id,
        objective=objective,
        start_time=start,
        stop_time=stop,
        target_spec=targeting or {},
        frequency_cap=int(spec.get("max_frequency") or 2),
        target_frequency_reset_period=int(spec.get("interval_days") or 7),
        budget=_flight_budget(lifetime_budget, daily_budget, start, stop),
        optimization_goal=optimization_goal,
        buying_type="AUCTION",
        campaign_group_id=campaign_id,
        frequency_control="target",
    )
    if isinstance(quote, dict) and quote.get("error"):
        return quote
    quote_id = (quote or {}).get("id") if isinstance(quote, dict) else None
    if not quote_id:
        return _make_error(
            f"the frequency prediction came back without an id: {str(quote)[:200]}",
            "TARGET_FREQUENCY_NO_QUOTE", "internal")

    # Attach the QUOTE, unreserved. A RESERVED buy books inventory first
    # (_reserve_rf_prediction), but an auction ad set does not: the prediction
    # Ads Manager attaches for this case reads back reservation_status=0, i.e.
    # still a forecast (52613806639142, on ad set 52613803845542, 2026-10-13).
    # Reserving it instead made Meta treat the ad set as having no usable bid
    # configuration — "Bid Amount Or Bid Constraints Required For Bid Strategy"
    # (subcode 2490487) — because a booked reservation prices the ad set, while
    # an auction one still bids.
    return str(quote_id)


async def create_adset(
    token: str,
    account_id: str,
    campaign_id: str,
    name: str,
    optimization_goal: str,
    billing_event: str,
    targeting: dict | None = None,
    status: str = "PAUSED",
    daily_budget: str | None = None,
    lifetime_budget: str | None = None,
    bid_amount: int | None = None,
    bid_strategy: str | None = None,
    bid_constraints: dict | None = None,
    promoted_object: dict | None = None,
    ad_set_goal: dict | None = None,
    frequency_control_specs: list | None = None,
    start_time: str | None = None,
    end_time: str | None = None,
    rf_prediction_id: str | None = None,
    destination_type: str | None = None,
    is_dynamic_creative: bool | None = None,
    is_incremental_attribution_enabled: bool | None = None,
    attribution_spec: list | None = None,
    saved_audience_id: str | None = None,
    adset_schedule: list | None = None,
    pacing_type: list | None = None,
) -> dict:
    # Qualify the flight window FIRST, before anything reads it. A frequency
    # prediction is priced from the same two timestamps the ad set carries, and
    # Meta rejects the pair if they disagree ("Campaign start time does not match
    # with original prediction", code 2625 subcode 1487614 — live 2026-10-14,
    # where the ad set said 09:00+0530 and the prediction had booked 09:00 UTC).
    # One conversion here keeps every consumer on the same instant.
    start_time = await _qualify_time(token, account_id, start_time)
    end_time = await _qualify_time(token, account_id, end_time)

    # A Saved Audience REPLACES the whole targeting object rather than merging
    # into it: it is itself a targeting spec (geo, age, interests), not a list of
    # people like a Custom Audience, and Meta's ad set takes one targeting dict.
    # Swapped here, at the last moment, so the guarantee holds whatever the
    # caller assembled — the alternative is suppressing fifteen separate
    # `targeting.*` emits upstream and hoping none is missed.
    if saved_audience_id:
        saved = await get_saved_audience(token, str(saved_audience_id))
        if isinstance(saved, dict) and saved.get("error"):
            return saved
        _saved_targeting = (saved or {}).get("targeting")
        if not isinstance(_saved_targeting, dict) or not _saved_targeting:
            return _make_error(
                f"Saved Audience {saved_audience_id} returned no targeting. Confirm "
                f"the id is a Saved Audience (not a Custom Audience) and that this "
                f"account can read it.",
                "SAVED_AUDIENCE_EMPTY",
                "validation",
            )
        logger.info("create_adset: saved audience %s replaces targeting (%d key(s))",
                    saved_audience_id, len(_saved_targeting))
        targeting = _saved_targeting

    if promoted_object and "page_id" in promoted_object:
        if not str(promoted_object["page_id"]).isdigit():
            return _make_error(
                f"Invalid page_id '{promoted_object['page_id']}' in promoted_object — "
                "page_id must be a numeric string. Call meta_get_account_pages to find it.",
                "INVALID_PAGE_ID",
                "validation",
            )

    ikey = _idempotency_key(account_id, campaign_id, name)
    logger.info("create_adset idempotency_key=%s account=%s campaign=%s name=%s", ikey, account_id, campaign_id, name)

    # Ads Manager's "Attribution model": Standard vs Incremental. Absent from the
    # HTML reference's Creating table but present in Meta's own generated SDKs
    # (AdAccount.create_ad_set and AdSet.api_update both list it as bool), so the
    # gap is in the docs, not the API. Eligibility is per account and objective —
    # Meta answers with its own error when an ad set may not use it.

    data: dict = {
        "campaign_id": campaign_id,
        "name": name,
        "status": status,
        "targeting": json.dumps(targeting),
        "optimization_goal": optimization_goal,
        "billing_event": billing_event,
    }
    # Reach & Frequency (RESERVED) ad sets reference a prediction that already
    # holds the reserved budget — Meta rejects daily/lifetime budget here.
    if is_incremental_attribution_enabled is not None:
        data["is_incremental_attribution_enabled"] = (
            "true" if is_incremental_attribution_enabled else "false")
    # Ads Manager's "Attribution setting": [{event_type, window_days}, ...].
    # Meta takes it as a JSON array and rejects a spec with no CLICK_THROUGH row.
    if attribution_spec:
        data["attribution_spec"] = json.dumps(attribution_spec)
    # A TARGET frequency needs a reserved prediction attached — on an AUCTION buy
    # too, not only a reservation. Read back off an auction Awareness ad set
    # published from Ads Manager (52613803845542, 2026-10-13): it carries BOTH
    # frequency_control_specs type=TARGET and rf_prediction_id. Sent without one,
    # Meta answers "To configure target frequency, attach a valid prediction"
    # (live 2026-10-05). Ads Manager makes the prediction for you; so do we.
    _target = next((s for s in (frequency_control_specs or [])
                    if str((s or {}).get("type") or "").upper() == "TARGET"), None)
    if _target and not rf_prediction_id:
        # Before the prediction, and into the same variable the ad set sends, so
        # the two carry one instant (code 2625 / 1487614 when they differ).
        start_time = _start_now_if_past(start_time)
        _booked = await _target_frequency_prediction(
            token, account_id,
            campaign_id=campaign_id, targeting=targeting, spec=_target,
            optimization_goal=optimization_goal,
            start_time=start_time, end_time=end_time,
            daily_budget=daily_budget, lifetime_budget=lifetime_budget,
        )
        if isinstance(_booked, dict) and _booked.get("error"):
            return _booked                         # say why, don't create a doomed ad set
        rf_prediction_id = _booked if isinstance(_booked, str) else None
    if rf_prediction_id:
        data["rf_prediction_id"] = rf_prediction_id
    # An AUCTION ad set keeps its OWN budget even with a prediction attached —
    # the prediction only carries the target frequency. Only a RESERVED buy is
    # priced by its prediction, which is why the budget is skipped there.
    if not rf_prediction_id or _target:
        if daily_budget:
            data["daily_budget"] = daily_budget
        if lifetime_budget:
            data["lifetime_budget"] = lifetime_budget
    if bid_amount is not None:
        data["bid_amount"] = str(bid_amount)
    # Sent even with a prediction attached. Dropping it looked right when Meta
    # answered "Bid Info Contradicts Optimization Goal" (subcode 1815060), but
    # the ad set Ads Manager itself built for this case reads back carrying BOTH
    # bid_strategy LOWEST_COST_WITHOUT_CAP and its own lifetime_budget beside
    # rf_prediction_id (52613803845542, 2026-10-13). Omitting it only moved the
    # error on to "Bid Amount Or Bid Constraints Required" (subcode 2490487).
    if bid_strategy:
        data["bid_strategy"] = bid_strategy
    if bid_constraints:
        data["bid_constraints"] = json.dumps(bid_constraints)
    if promoted_object:
        data["promoted_object"] = json.dumps(promoted_object)
    # Customer lifecycle strategy: {type, existing_customers_exclusions, ...}.
    if ad_set_goal:
        data["ad_set_goal"] = json.dumps(ad_set_goal)
    # Auction frequency cap. REACH goal under Awareness/Engagement only.
    if frequency_control_specs:
        data["frequency_control_specs"] = json.dumps(frequency_control_specs)
    # Delivery pacing has to be stated when a prediction is attached. It is the
    # ONLY field the ad set Ads Manager built for this case carries that we did
    # not send (52613803845542 reads back pacing_type ["standard"]), and leaving
    # it out is answered with "Bid Info Contradicts Optimization Goal ... Fields
    # at fault: bid_info" (subcode 1815060) — pacing is part of that bid info.
    if rf_prediction_id and not data.get("pacing_type"):
        data["pacing_type"] = json.dumps(["standard"])
    # Already carries the account's offset — qualified at the top of this
    # function so the prediction and the ad set agree on the same instant.
    if start_time:
        data["start_time"] = start_time
    if end_time:
        data["end_time"] = end_time
    if destination_type:
        data["destination_type"] = destination_type
    # Dynamic Creative is an AD SET flag, and the ad inherits it: a DCO creative
    # under a normal ad set is rejected with "Dynamic Creative ads can only be
    # created under Dynamic Creative Ad Sets". The rulebook has always emitted
    # this (answers.adset.is_dynamic_creative) and this function has always
    # accepted it — but nothing ever put it in the payload, so it was dropped on
    # the floor and every Dynamic-creative row failed at the ad.
    if is_dynamic_creative is not None:
        data["is_dynamic_creative"] = "true" if is_dynamic_creative else "false"
    # Ad scheduling (dayparting). The rulebook has always emitted adset_schedule +
    # pacing_type, but with no parameter here both were dropped and the ad set ran
    # around the clock. A schedule without day_parting pacing is ignored by Meta.
    if adset_schedule:
        data["adset_schedule"] = json.dumps(adset_schedule)
    if pacing_type:
        data["pacing_type"] = json.dumps(pacing_type)
    return await _post(f"{account_id}/adsets", token, data)


# Seed budget (minor units) POSTed in REACH mode purely to make Meta compute the
# full curve_budget_reach. The curve is the same regardless of the seed; Meta snaps
# up to its true minimum if this is too low. Matches a verified-working manual call.
_RF_SEED_BUDGET_MINOR = 500_000


def _curve_points(curve: Any) -> list[tuple[float, float]]:
    """Normalize Meta's `curve_budget_reach` into a sorted [(budget, reach), …] list.

    Meta returns this field in more than one shape across API versions:
      - dict mapping budget→reach:  {"10000": 50000, "20000": 95000, …}
      - parallel arrays:            {"budget": [...], "reach": [...]}
      - list of point dicts:        [{"budget": 10000, "reach": 50000}, …]
    Returns points sorted ascending by budget. Empty list if unparseable.
    """
    if not curve:
        return []
    if isinstance(curve, str):
        try:
            curve = json.loads(curve)
        except (json.JSONDecodeError, TypeError):
            return []

    points: list[tuple[float, float]] = []
    try:
        if isinstance(curve, dict) and "budget" in curve and "reach" in curve:
            budgets = curve.get("budget") or []
            reaches = curve.get("reach") or []
            for b, r in zip(budgets, reaches):
                points.append((float(b), float(r)))
        elif isinstance(curve, dict):
            for b, r in curve.items():
                points.append((float(b), float(r)))
        elif isinstance(curve, list):
            for pt in curve:
                if isinstance(pt, dict) and "budget" in pt and "reach" in pt:
                    points.append((float(pt["budget"]), float(pt["reach"])))
    except (TypeError, ValueError):
        return []
    return sorted(points, key=lambda p: p[0])


def _budget_for_reach(curve: Any, target_reach: float) -> int | None:
    """Budget for a target reach, linearly interpolated between curve points.

    The curve_budget_reach is a discrete sample of Meta's reach↔budget curve;
    Meta itself interpolates between points (see `interpolated_reach`). We do the
    same so the estimate matches Ads Manager instead of snapping to the next
    sample. Clamps at the curve's min/max — never extrapolates beyond the data.
    """
    points = _curve_points(curve)  # sorted ascending by budget; reach is monotonic
    if not points:
        return None
    # Below the first point → clamp to the minimum budget.
    if target_reach <= points[0][1]:
        return int(round(points[0][0]))
    # Above the last point → clamp to the maximum budget.
    if target_reach >= points[-1][1]:
        return int(round(points[-1][0]))
    # Find the bracketing points [lo, hi] where lo.reach <= target < hi.reach.
    for (b0, r0), (b1, r1) in zip(points, points[1:]):
        if r0 <= target_reach <= r1:
            if r1 == r0:  # flat segment — no budget distinction
                return int(round(b0))
            frac = (target_reach - r0) / (r1 - r0)
            return int(round(b0 + frac * (b1 - b0)))
    return int(round(points[-1][0]))


def _reach_for_budget(curve: Any, target_budget: float) -> int | None:
    """Reach for a target budget, linearly interpolated between curve points.

    Mirror of _budget_for_reach — interpolates rather than snapping to the
    largest point ≤ budget, matching Meta's own interpolation. Clamps at bounds.
    """
    points = _curve_points(curve)  # sorted ascending by budget
    if not points:
        return None
    if target_budget <= points[0][0]:
        return int(round(points[0][1]))
    if target_budget >= points[-1][0]:
        return int(round(points[-1][1]))
    for (b0, r0), (b1, r1) in zip(points, points[1:]):
        if b0 <= target_budget <= b1:
            if b1 == b0:  # same budget — no interpolation possible
                return int(round(r1))
            frac = (target_budget - b0) / (b1 - b0)
            return int(round(r0 + frac * (r1 - r0)))
    return int(round(points[-1][1]))


async def _reserve_rf_prediction(
    token: str,
    account_id: str,
    rf_prediction_id: str,
) -> dict:
    """Book a quoted (status=1) R&F prediction so Meta reserves the inventory.

    Per Meta's R&F docs, a prediction at status=1 is only an *unreserved
    forecast* (reservation_status=0). To attach it to an ad set you must first
    POST action=reserve with the quote id — this RETURNS A NEW reservation id,
    which is what the ad set's rf_prediction_id must reference (attaching the raw
    quote id triggers "review and reserve your ad set before publishing"). The
    reserve is asynchronous, so we poll the new id until it reaches status=1
    (SUCCESS); status 15 = FAIL (insufficient inventory).

    Returns {"id": <reserved_id>} on success, or an error dict.
    """
    data = {"action": "reserve", "rf_prediction_id": rf_prediction_id}
    logger.info("_reserve_rf_prediction quote_id=%s account=%s", rf_prediction_id, account_id)
    result = await _post(f"{account_id}/reachfrequencypredictions", token, data)
    if isinstance(result, dict) and "error" in result:
        return result
    reserved_id = (result.get("id") if isinstance(result, dict) else None) or rf_prediction_id
    logger.info("_reserve_rf_prediction → reserved_id=%s (polling for SUCCESS)", reserved_id)

    # Poll the reservation until Meta confirms it (status 2=PENDING → 1=SUCCESS;
    # 15=FAIL = not enough inventory). If the id isn't independently readable we
    # still return it and let the ad-set create surface any remaining problem.
    for attempt in range(1, 16):  # 15 × 2s = 30s max
        detail = await _get(f"{reserved_id}", token, {"fields": "id,status,reservation_status"})
        if isinstance(detail, dict) and "error" in detail:
            logger.warning("_reserve_rf_prediction poll read error: %s", detail.get("error"))
            return {"id": reserved_id}
        status = detail.get("status")
        logger.info(
            "_reserve_rf_prediction %s poll attempt=%d status=%s reservation_status=%s",
            reserved_id, attempt, status, detail.get("reservation_status"),
        )
        if status in (1, "1"):
            return {"id": reserved_id}
        if status in (2, "2"):
            await asyncio.sleep(2)
            continue
        # Meta returns the ACTUAL minimums on the prediction, and they are the
        # only actionable part of this failure — "try a lower reach" is useless
        # without the floor. Read them off the same object we just polled and
        # put them in the message, so a spreadsheet row comes back with the
        # number to use instead of an instruction to guess.
        detail_min = await _get(f"{reserved_id}", token, {
            "fields": "external_minimum_reach,external_minimum_budget,"
                      "external_reach,external_budget",
        })
        floors = ""
        if isinstance(detail_min, dict) and "error" not in detail_min:
            bits = []
            if detail_min.get("external_minimum_reach"):
                bits.append("minimum reach %s" % detail_min["external_minimum_reach"])
            if detail_min.get("external_minimum_budget"):
                bits.append("minimum budget %s (minor units)"
                            % detail_min["external_minimum_budget"])
            if bits:
                floors = " Meta's floor for this targeting and flight: %s." % ", ".join(bits)
        return _make_error(
            "Meta could not reserve this audience (not enough inventory for the "
            "requested reach/budget over this flight)." + floors +
            " Try a lower reach, a higher budget, or broader targeting, then "
            "create the reservation again. (reservation status %s)"
            % detail.get("status"),
            "RF_RESERVE_FAILED",
            "validation",
        )
    return {"id": reserved_id}


async def _get_or_create_pbia(token: str, page_id: str) -> str | None:
    """Get (or create) the Page-Backed Instagram Account id for a Facebook Page.

    A PBIA is a synthetic Instagram identity that borrows the Page's name +
    profile picture, letting Instagram placements run when the Page has NO
    connected Instagram account ("Instagram via Facebook Page"). A Page has at
    most one. Returns the PBIA id, or None if it couldn't be resolved/created.

    The page_backed_instagram_accounts edge is PAGE-SCOPED — it must be called
    with a Page Access Token (a user token returns "(#190) This method must be
    called with a Page Access Token"). So we exchange the user token for a page
    token first.
    """
    page_token, err = await _get_page_token(token, page_id)
    if err or not page_token:
        logger.warning(
            "_get_or_create_pbia: couldn't get a Page token for page=%s (%s)",
            page_id, (err.get("error") if isinstance(err, dict) else err),
        )
        return None

    # Reuse an existing PBIA if the Page already has one.
    existing = await _get(
        f"{page_id}/page_backed_instagram_accounts", page_token, {"fields": "id"}
    )
    if isinstance(existing, dict) and "error" not in existing:
        rows = existing.get("data") or []
        if rows and isinstance(rows, list) and isinstance(rows[0], dict) and rows[0].get("id"):
            pbia_id = str(rows[0]["id"])
            logger.info("_get_or_create_pbia reuse page=%s pbia=%s", page_id, pbia_id)
            return pbia_id

    # None yet — create one (POST takes no params beyond the access token).
    created = await _post(f"{page_id}/page_backed_instagram_accounts", page_token, {})
    if isinstance(created, dict) and created.get("id"):
        pbia_id = str(created["id"])
        logger.info("_get_or_create_pbia created page=%s pbia=%s", page_id, pbia_id)
        return pbia_id

    logger.warning("_get_or_create_pbia failed page=%s resp=%s", page_id, str(created)[:300])
    return None


async def _get_page_connected_instagram(token: str, page_id: str) -> str | None:
    """Return the id of the REAL Instagram account connected to a Page, if any.

    When a Page has a real connected IG account, Meta requires THAT account (not a
    Page-Backed Instagram Account) as the ad's Instagram actor — otherwise the
    creative is rejected with "The Instagram actor must be an Instagram account
    that is currently linked to the Page". Reading instagram_business_account /
    connected_instagram_account needs the `instagram_basic` permission; without it
    (or when no IG is linked) the fields are absent and we return None so the
    caller falls back to a PBIA. Returns the IG id, or None.
    """
    detail = await _get(
        f"{page_id}",
        token,
        {"fields": "instagram_business_account{id},connected_instagram_account{id}"},
    )
    logger.info("_get_page_connected_instagram page=%s raw_response=%s", page_id, detail)
    if isinstance(detail, dict) and "error" not in detail:
        for field in ("instagram_business_account", "connected_instagram_account"):
            ig = detail.get(field)
            if isinstance(ig, dict) and ig.get("id"):
                ig_id = str(ig["id"])
                logger.info(
                    "_get_page_connected_instagram page=%s ig=%s (%s)", page_id, ig_id, field
                )
                return ig_id
    return None


# Optimization goal used purely for the audience-size delivery estimate that
# accompanies an R&F prediction (it doesn't affect the reservation itself).
_RF_OBJECTIVE_TO_DELIVERY_GOAL = {
    "OUTCOME_AWARENESS":  "REACH",
    "OUTCOME_ENGAGEMENT": "THRUPLAY",
    "OUTCOME_TRAFFIC":    "LINK_CLICKS",
}


async def _get_rf_audience_size(
    token: str, account_id: str, target_spec: dict, objective: str
) -> tuple[int | None, int | None]:
    """Return (lower, upper) monthly-active audience size for a target spec.

    This is the "Estimated audience size" Meta shows next to an R&F prediction —
    the total addressable audience for the targeting, which the prediction object
    itself does NOT expose. We read it from the account delivery_estimate edge.
    Targeting must be demographic/geo/placement only (no reach/budget). Returns
    (None, None) if Meta can't estimate it (never fatal to the prediction).
    """
    goal = _RF_OBJECTIVE_TO_DELIVERY_GOAL.get(objective, "REACH")
    est = await _get(
        f"{account_id}/delivery_estimate",
        token,
        {"optimization_goal": goal, "targeting_spec": json.dumps(target_spec)},
    )
    if isinstance(est, dict) and "error" not in est:
        rows = est.get("data") or []
        if rows and isinstance(rows[0], dict):
            lo = rows[0].get("estimate_mau_lower_bound")
            hi = rows[0].get("estimate_mau_upper_bound")
            return (lo, hi)
    logger.info("rf audience-size estimate unavailable: %s", str(est)[:200])
    return (None, None)


def _reach_at_target_frequency(
    freq_map: Any, reach: int | None, target_freq: int | None
) -> float | None:
    """Percent of the reached audience that sees the ad at least `target_freq`
    times, read from Meta's frequency_distribution_map_agg.

    Each row's `value` is a cumulative reach histogram: value[0] = reach at
    frequency >= 1 (i.e. total reach at that point), value[1] = reach at >= 2, …
    We pick the row whose total reach (value[0]) is closest to our reach point,
    then return value[target_freq-1] / value[0] * 100. The target frequency is
    the per-window frequency cap the user set. Returns None if unavailable.
    """
    if not isinstance(freq_map, list) or not freq_map or not reach or not target_freq:
        return None
    best: list | None = None
    best_diff: int | None = None
    for row in freq_map:
        vals = row.get("value") if isinstance(row, dict) else None
        if not isinstance(vals, list) or not vals:
            continue
        diff = abs(int(vals[0]) - int(reach))
        if best_diff is None or diff < best_diff:
            best_diff, best = diff, vals
    if not best or not best[0]:
        return None
    idx = min(max(int(target_freq), 1), len(best)) - 1
    return round(best[idx] / best[0] * 100, 1)


async def create_rf_prediction(
    token: str,
    account_id: str,
    *,
    objective: str,
    start_time: int,
    stop_time: int,
    target_spec: dict,
    frequency_cap: int,
    prediction_mode: int = 1,
    reach: int | None = None,
    budget: int | None = None,
    target_frequency_reset_period: int | None = None,
    destination_id: str | None = None,
    destination_ids: list | None = None,
    story_event_type: int | None = None,
    optimization_goal: str | None = None,
    buying_type: str | None = None,
    campaign_group_id: str | None = None,
    frequency_control: str = "cap",
) -> dict:
    """Create a Meta Reach & Frequency prediction and read the estimate from its curve.

    Flow (POST → poll GET → read curve), mirroring a verified-working manual call:
      1. POST the prediction params using the natural mode for the intent.
      2. Poll until status==1 (SUCCESS), which populates curve_budget_reach.
      3. Read the answer from the curve (see below). No standalone reserve here —
         the reservation happens when the ad set attaches this rf_prediction_id.

    prediction_mode per intent (both verified working once the request shape is
    correct — legacy objective, country geo, fb feed + Audience Network placements):
      - REACH intent (caller passes `reach`):  prediction_mode=0, send reach →
        Meta predicts budget; we read it from the curve (_budget_for_reach).
      - BUDGET intent (caller passes `budget`): prediction_mode=1, send budget →
        Meta predicts reach; we read it from the curve (_reach_for_budget).

    Meta status codes: 2 = PENDING (poll), 1 = SUCCESS, anything else = failure.

    The `prediction_mode` arg is accepted for back-compat but ignored — the mode is
    derived from whether reach or budget is supplied.
    Returns {id, external_reach, external_budget, status} on success.
    """
    ikey = _idempotency_key(account_id, start_time, stop_time, reach, budget, frequency_cap)
    logger.info(
        "create_rf_prediction idempotency_key=%s account=%s objective=%s mode=%s reach=%s budget=%s",
        ikey, account_id, objective, prediction_mode, reach, budget,
    )

    # Safety guard: a reservation flight must run forward in time. If the campaign
    # dates arrived reversed (start >= stop) — e.g. start/end swapped during field
    # extraction — swap them so Meta gets a valid window instead of failing.
    if start_time is not None and stop_time is not None and start_time >= stop_time:
        logger.warning(
            "create_rf_prediction flight reversed (start=%s >= stop=%s) — swapping",
            start_time, stop_time,
        )
        start_time, stop_time = stop_time, start_time

    # The reachfrequencypredictions endpoint expects a LEGACY objective in its
    # `objective` field for most objectives — ODAX values like OUTCOME_AWARENESS
    # are not valid there (it maps to REACH). The campaign keeps its ODAX
    # objective; only the prediction uses the legacy one.
    #
    # ENGAGEMENT is the exception. A reserved Engagement campaign is a ThruPlay
    # video buy, and Meta requires the prediction to be created with the ODAX
    # objective OUTCOME_ENGAGEMENT *together with* optimization_goal=THRUPLAY
    # (set below). Any legacy objective (VIDEO_VIEWS resolves to AWARENESS,
    # POST_ENGAGEMENT is no longer offered) makes the ad set attach fail with
    # "prediction objective should match campaign objective". Verified end-to-end
    # against the Graph API: OUTCOME_ENGAGEMENT + THRUPLAY is the only combination
    # that both creates the prediction and attaches to the ad set.
    _ODAX_TO_LEGACY_RF_OBJECTIVE = {
        "OUTCOME_AWARENESS":  "REACH",
        "OUTCOME_TRAFFIC":    "LINK_CLICKS",
        "OUTCOME_VIDEO_VIEWS": "VIDEO_VIEWS",
    }
    legacy_objective = _ODAX_TO_LEGACY_RF_OBJECTIVE.get(objective, objective)

    # VIDEO reservation under AWARENESS: a THRUPLAY / 2-second-video-views ad set
    # is a VIDEO buy, but the default AWARENESS→REACH mapping above declares a
    # NON-video format, so Meta rejects the video ad at attach ("you didn't
    # select that your ad format would include video"). The fix is the legacy
    # objective VIDEO_VIEWS — which this file already documents as "resolves to
    # AWARENESS" (see the ENGAGEMENT note above), so it BOTH declares the video
    # format AND stays in the Awareness family the campaign needs to match.
    # (This is why the earlier story_event_type=1..4 attempts failed — they kept
    # objective=REACH, a non-video objective, and toggled the wrong lever.)
    # ENGAGEMENT keeps its own ODAX+THRUPLAY path below, unchanged.
    _VIDEO_GOALS = {"THRUPLAY", "TWO_SECOND_CONTINUOUS_VIDEO_VIEWS", "VIDEO_VIEWS"}
    if objective == "OUTCOME_AWARENESS" and (optimization_goal or "").upper() in _VIDEO_GOALS:
        legacy_objective = "VIDEO_VIEWS"

    # Advantage+ placements need a promoted Page (destination_id). Auto-resolve
    # the account's first connected Facebook Page and its linked Instagram account
    # (if any). Caller-provided destinations win. `has_instagram` tracks whether a
    # real IG account exists — Instagram placements can only be requested when one
    # does, otherwise Meta returns "Please select an Instagram account to promote".
    has_instagram = False
    # AUCTION predictions take no destination. The auto-resolve below exists for
    # reservations, where Advantage+ placements need a promoted Page; run for an
    # auction quote it attaches the account's first Page AND its linked Instagram,
    # and Meta then refuses the mixed placement set: "The configured placements
    # are not valid; You can't use an Instagram account when you've selected a
    # non-Instagram placement" (code 2625 subcode 1885239, live 2026-10-13). The
    # ad set carries its own page and creative, so the quote needs none.
    if (not destination_id and not destination_ids
            and str(buying_type or "").upper() != "AUCTION"):
        try:
            pages = await get_account_pages(token, account_id)
            fb_pages = (pages or {}).get("facebook_pages") or []
            ig_accts = (pages or {}).get("instagram_accounts") or []
            if fb_pages:
                page_id = str(fb_pages[0]["id"])
                resolved = [page_id]
                ig = next(
                    (a for a in ig_accts if str(a.get("facebook_page_id")) == page_id),
                    None,
                )
                if ig and ig.get("id"):
                    resolved.append(str(ig["id"]))
                    has_instagram = True
                destination_ids = resolved
                logger.info(
                    "create_rf_prediction auto-resolved destination_ids=%s (page=%s, instagram=%s)",
                    resolved, fb_pages[0].get("name"), has_instagram,
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("create_rf_prediction page auto-resolve failed: %s", exc)

    dest_ids = destination_ids or ([destination_id] if destination_id else [])

    # Placements are USER-DRIVEN across Facebook / Instagram / Audience Network:
    # the caller (rf_prediction_node) sets publisher_platforms + per-platform
    # positions from what the user picked. We RESPECT those and only fall back to
    # Facebook Feed when nothing was provided. Age/gender are user-driven too
    # (omitted here when absent → Meta defaults). Messenger isn't part of this flow.
    spec = dict(target_spec or {})
    spec.setdefault("publisher_platforms", ["facebook"])
    spec.setdefault("facebook_positions", ["feed"])
    spec.pop("messenger_positions", None)

    # Instagram identity: when Instagram is a selected platform, the prediction
    # requires an IG account or it fails with "Please select an Instagram account
    # to promote". This Page has no connected IG account, so we use a Page-Backed
    # Instagram Account (PBIA) — a synthetic IG identity built from the Page (its
    # name + picture). Pass the PBIA id as instagram_destination_id. If a real IG
    # account was auto-resolved (has_instagram), prefer that.
    instagram_destination_id: str | None = None
    if "instagram" in (spec.get("publisher_platforms") or []):
        if has_instagram and len(dest_ids) > 1:
            instagram_destination_id = str(dest_ids[1])
        else:
            page_for_ig = str(dest_ids[0]) if dest_ids else None
            if page_for_ig:
                instagram_destination_id = await _get_or_create_pbia(token, page_for_ig)
        if instagram_destination_id:
            # Meta requires the Instagram id to live in destination_ids alongside
            # the Page id (the dedicated instagram_destination_id field alone is
            # NOT enough — it still 400s "select an Instagram account"). So append
            # the IG/PBIA id to destination_ids → [page_id, ig_id].
            if instagram_destination_id not in dest_ids:
                dest_ids = dest_ids + [instagram_destination_id]
        else:
            logger.warning(
                "create_rf_prediction: Instagram selected but no IG identity could be "
                "resolved (page=%s) — Meta may reject with 'select an Instagram account'",
                dest_ids[0] if dest_ids else None,
            )

    # ── Step 1: Create the prediction ────────────────────────────────────────
    # Use the NATURAL prediction_mode for the caller's intent — both work now
    # that the request shape is correct (legacy objective, country geo, fb feed +
    # Audience Network placements). Each mode reserves at the user's actual input:
    #   REACH intent  (reach given)  → prediction_mode=0, send reach → Meta predicts budget.
    #   BUDGET intent (budget given) → prediction_mode=1, send budget → Meta predicts reach.
    # In both cases the full curve_budget_reach is returned and we read the other
    # side from it. Field shape (stop_time, no destination/buying_type/
    # campaign_group_id) matches a verified-working manual prediction.
    data: dict = {
        "objective": legacy_objective,
        "start_time": start_time,
        # Meta's reachfrequencypredictions endpoint names the flight end
        # `end_time` (campaigns use `stop_time`); the quote action rejects the
        # request with "Parameter end_time is required" otherwise.
        "end_time": stop_time,
        "target_spec": json.dumps(spec),
    }
    # Omitted, Meta quotes a RESERVED prediction — right for a reservation buy,
    # wrong for an auction one. An auction ad set refuses a reserved prediction
    # with "Bid Info Contradicts Optimization Goal ... Fields at fault: bid_info"
    # (subcode 1815060). Ours read back buying_type RESERVED where the one Ads
    # Manager quoted for the same ad set read AUCTION — the only field that
    # differed between them (52613816280542 vs 52613806639142, 2026-10-13).
    # Only sent when a caller asks for it, so the reservation path is untouched.
    if buying_type:
        data["buying_type"] = buying_type
    # Engagement reservations are ThruPlay video buys: the ODAX objective above
    # is only accepted alongside optimization_goal=THRUPLAY, and this pairing is
    # what lets the resulting prediction attach to the OUTCOME_ENGAGEMENT ad set
    # (which itself must use optimization_goal=THRUPLAY + destination_type=ON_VIDEO).
    if objective == "OUTCOME_ENGAGEMENT":
        data["optimization_goal"] = "THRUPLAY"

    # Frequency window in HOURS (reset days × 24, default 7d). The same number the
    # user gave ("N times every D days") drives either mode.
    reset_hours = int(target_frequency_reset_period or 7) * 24
    if str(frequency_control).lower() == "target":
        # TARGET (balanced) frequency: Meta optimizes toward an AVERAGE frequency
        # instead of a hard cap. Requires is_balanced_frequency + target_frequency
        # + an optimization_goal (REACH for Awareness, THRUPLAY for Engagement);
        # frequency_cap must NOT be sent in this mode. Crucially, target frequency
        # is only accepted with the ODAX objective (OUTCOME_AWARENESS /
        # OUTCOME_ENGAGEMENT) — the legacy REACH objective is rejected with
        # "Target frequency can only be used … campaign objectives of Awareness or
        # Engagement". So override the legacy mapping with the ODAX objective here.
        # (Verified against the API.)
        data["objective"] = objective
        data["is_balanced_frequency"] = "true"
        data["target_frequency"] = frequency_cap
        data["target_frequency_reset_period"] = reset_hours
        data.setdefault(
            "optimization_goal",
            "THRUPLAY" if objective == "OUTCOME_ENGAGEMENT" else "REACH",
        )
    else:
        # CAP frequency (default): hard max of N per window. Without an explicit
        # reset period Meta treats frequency_cap as a LIFETIME cap over the whole
        # flight, which collapses frequency and massively inflates reach — so we
        # always send interval_frequency_cap_reset_period (HOURS).
        data["frequency_cap"] = frequency_cap
        data["interval_frequency_cap_reset_period"] = reset_hours
    if reach is not None:
        data["prediction_mode"] = 0
        data["reach"] = reach
    else:
        data["prediction_mode"] = 1
        data["budget"] = budget if budget is not None else _RF_SEED_BUDGET_MINOR
    if dest_ids:
        # Meta expects destination_ids as a JSON array string (form-encoding a
        # Python list would send repeated keys, which Meta rejects with #100).
        data["destination_ids"] = json.dumps(dest_ids)
    if instagram_destination_id:
        # Dedicated field for the Instagram identity (PBIA or real IG account) —
        # required whenever 'instagram' is in publisher_platforms.
        data["instagram_destination_id"] = instagram_destination_id

    logger.info(
        "create_rf_prediction POST objective=%s(legacy from %s) prediction_mode=%s "
        "reach=%s budget=%s freq_cap=%s destination_ids=%s target_spec=%s",
        legacy_objective, objective, data["prediction_mode"], data.get("reach"),
        data.get("budget"), frequency_cap, dest_ids, data.get("target_spec"),
    )
    created = await _post(f"{account_id}/reachfrequencypredictions", token, data)
    if isinstance(created, dict) and "error" in created:
        return created
    prediction_id = created.get("id") if isinstance(created, dict) else None
    if not prediction_id:
        return _make_error(
            "Reach & Frequency prediction did not return an id.",
            "RF_NO_ID",
            "api",
        )

    # Poll until Meta finishes computing the prediction.
    # Meta status codes (per Meta's R&F docs + official OptiMate sample):
    #   2  = PENDING  → still computing, keep polling
    #   1  = SUCCESS  → reservable; external_budget / curve_budget_reach populated
    #   15 = FAIL     → not enough inventory
    #   any other terminal value (3, 12, 14, …) → non-reservable failure
    # Success is strictly: prediction_progress == 100 AND status == 1.
    fields = (
        "id,status,frequency_cap,external_reach,external_budget,external_impression,"
        "external_minimum_budget,external_maximum_budget,"
        "external_minimum_reach,external_maximum_reach,"
        "prediction_progress,reservation_status,curve_budget_reach{budget,reach},"
        "frequency_distribution_map_agg"
    )
    detail: dict = {}
    ext_budget: int | None = None
    ext_reach: int | None = None
    done = False

    for attempt in range(1, 21):  # 20 × 3s = 60s max
        detail = await _get(f"{prediction_id}", token, {"fields": fields})
        if isinstance(detail, dict) and "error" in detail:
            return detail
        status = detail.get("status")
        progress = detail.get("prediction_progress")
        logger.info(
            "create_rf_prediction %s poll attempt=%d status=%s progress=%s",
            prediction_id, attempt, status, progress,
        )
        if status in (1, "1") and progress in (100, "100", None):
            curve = detail.get("curve_budget_reach")
            logger.info(
                "create_rf_prediction %s SUCCESS: ext_reach=%s ext_budget=%s "
                "min_budget=%s max_budget=%s curve_type=%s curve=%s",
                prediction_id,
                detail.get("external_reach"), detail.get("external_budget"),
                detail.get("external_minimum_budget"), detail.get("external_maximum_budget"),
                type(curve).__name__, str(curve)[:800],
            )
            # The prediction was always created in budget mode, so the answer the
            # user wants comes from the curve:
            #   REACH intent (reach given): look up the budget for that reach.
            #   BUDGET intent (budget given): look up the reach for that budget.
            if reach is not None:
                ext_reach  = reach
                ext_budget = _budget_for_reach(curve, reach)
            else:
                ext_budget = budget
                ext_reach  = _reach_for_budget(curve, budget)
            logger.info(
                "create_rf_prediction %s derived from curve: reach=%s budget=%s",
                prediction_id, ext_reach, ext_budget,
            )
            done = True
            break
        if status in (2, "2"):
            # Still computing — keep polling.
            await asyncio.sleep(3)
            continue
        # Any other terminal status (15=FAIL, 3, 12, 14, …) is a failure.
        logger.warning(
            "create_rf_prediction %s FAILED status=%s full_detail=%s",
            prediction_id, status, detail,
        )
        return {
            "error": {
                "message": (
                    "Meta could not reserve this audience for the requested "
                    "reach/budget. Try a lower reach, a higher budget, or broader targeting."
                ),
                "code": "RF_PREDICTION_FAILED",
                "type": "validation",
                # Pass the valid range back so the LLM service can show a specific
                # actionable message instead of the generic retry prompt.
                "external_minimum_budget": detail.get("external_minimum_budget"),
                "external_maximum_budget": detail.get("external_maximum_budget"),
                "external_minimum_reach":  detail.get("external_minimum_reach"),
                "external_maximum_reach":  detail.get("external_maximum_reach"),
            }
        }

    if not done:
        return {"id": prediction_id, "status": "pending", "external_reach": None, "external_budget": None}

    # Extra estimate metrics shown next to the prediction (Meta Ads Manager parity):
    #   CPM               = budget / impressions × 1000   (minor units, ÷100 → major)
    #   average_frequency = impressions / reach
    #   reach_at_target_frequency = % of reach seeing the ad ≥ frequency_cap times
    #   audience_size     = total addressable audience (separate delivery_estimate)
    # All are best-effort: a missing input just yields None and is omitted upstream.
    impressions = detail.get("external_impression")
    cpm_minor: float | None = None
    avg_frequency: float | None = None
    if impressions:
        if ext_budget:
            cpm_minor = round(ext_budget / impressions * 1000, 2)
        if ext_reach:
            avg_frequency = round(impressions / ext_reach, 2)
    reach_at_target = _reach_at_target_frequency(
        detail.get("frequency_distribution_map_agg"), ext_reach, frequency_cap
    )
    audience_lower, audience_upper = await _get_rf_audience_size(
        token, account_id, spec, objective
    )
    logger.info(
        "create_rf_prediction %s metrics: impressions=%s cpm_minor=%s avg_freq=%s "
        "reach_at_target_freq=%s%% audience=%s-%s",
        prediction_id, impressions, cpm_minor, avg_frequency,
        reach_at_target, audience_lower, audience_upper,
    )

    # No standalone reserve here — that's premature (and caused error 2628 on an
    # unconfirmed prediction). The reservation happens when the ad set is created
    # with this rf_prediction_id. We just return the prediction id + the estimate
    # read from the curve, exactly like a verified working manual prediction.
    return {
        "id": prediction_id,
        "status": "1",
        "external_reach": ext_reach,
        "external_budget": ext_budget,
        "frequency_cap": detail.get("frequency_cap"),
        # Ads-Manager-parity estimate metrics (minor units for money; None when
        # Meta didn't return the inputs).
        "external_impression": impressions,
        "cpm": cpm_minor,
        "average_frequency": avg_frequency,
        "reach_at_target_frequency": reach_at_target,
        "audience_size_lower": audience_lower,
        "audience_size_upper": audience_upper,
        # The exact reserved spec, so the downstream RESERVED ad set can reproduce
        # it verbatim (Meta requires the ad set targeting/flight to match the
        # reserved prediction). target_spec is the enriched dict we POSTed.
        "target_spec": spec,
        "start_time": start_time,
        "stop_time": stop_time,
        "destination_ids": dest_ids,
    }


async def update_adset(
    token: str,
    adset_id: str,
    name: str | None = None,
    status: str | None = None,
    daily_budget: str | None = None,
    lifetime_budget: str | None = None,
    bid_strategy: str | None = None,
    bid_amount: int | None = None,
    bid_constraints: dict | None = None,
    targeting: dict | None = None,
    frequency_control_specs: list | None = None,
    promoted_object: dict | None = None,
    adset_schedule: list | None = None,
    pacing_type: list | None = None,
) -> dict:
    data: dict = {}
    if name:
        data["name"] = name
    if status:
        data["status"] = status
    if daily_budget:
        data["daily_budget"] = daily_budget
    if lifetime_budget:
        data["lifetime_budget"] = lifetime_budget
    if bid_strategy:
        data["bid_strategy"] = bid_strategy
    if bid_amount is not None:
        data["bid_amount"] = str(bid_amount)
    if bid_constraints:
        data["bid_constraints"] = json.dumps(bid_constraints)
    if targeting:
        data["targeting"] = json.dumps(targeting)
    if frequency_control_specs:
        data["frequency_control_specs"] = json.dumps(frequency_control_specs)
    if promoted_object:
        data["promoted_object"] = json.dumps(promoted_object)
    if adset_schedule:
        data["adset_schedule"] = json.dumps(adset_schedule)
    if pacing_type:
        data["pacing_type"] = json.dumps(pacing_type)
    if not data:
        return _make_error(NO_UPDATE_FIELDS, "NO_UPDATE_FIELDS", "validation")
    result = await _post(adset_id, token, data)
    if "error" not in result:
        result["confirmation_link"] = (
            f"https://www.facebook.com/adsmanager/manage/adsets?selected_adset_id={adset_id}"
        )
    return result


# ---------------------------------------------------------------------------
# Ads
# ---------------------------------------------------------------------------

async def get_ads(
    token: str,
    account_id: str,
    limit: int,
    campaign_id: str | None = None,
    adset_id: str | None = None,
    after: str | None = None,
    name_filter: str | None = None,
    status_filter: str | list | None = None,
    fields: str | None = None,
    max_rows: int | None = None,
) -> dict:
    params: dict = {
        # Optional `fields` override; defaults to the existing heavy set (with the
        # nested creative{...}) so other callers are unaffected. QC tree fetch
        # passes a light set to stay under Meta's response-size cap.
        "fields": fields or (
            "id,name,status,effective_status,adset_id,campaign_id,"
            "campaign{id,name},adset{id,name},"
            "creative{id,name,body,title,image_url},"
            "created_time,updated_time"
        ),
        "limit": limit,
    }
    if status_filter:
        statuses = status_filter if isinstance(status_filter, list) else [status_filter]
        params["effective_status"] = json.dumps(statuses)
    if after:
        params["after"] = after

    # Scope by switching the EDGE, not by passing a parameter: /{account_id}/ads
    # has no campaign_id/adset_id param, so Meta silently ignored them and
    # returned every ad in the account — "ads of campaign X" came back
    # account-wide. Same pattern get_adsets already uses. Most specific wins.
    if adset_id:
        endpoint = f"{adset_id}/ads"
    elif campaign_id:
        endpoint = f"{campaign_id}/ads"
    else:
        endpoint = f"{account_id}/ads"

    async def _query(operator: str | None, value: str | None = None):
        p = dict(params)
        if operator and value:
            p["filtering"] = json.dumps([{"field": "name", "operator": operator, "value": value}])
        # Whole edge (from `after` when given) — see get_campaigns.
        res = await _drain(await _get(endpoint, token, p), token, max_rows=max_rows)
        if isinstance(res, dict) and not res.get("error"):
            res["next_cursor"] = None
        return res

    if not name_filter:
        res = await _query(None)
    else:
        res = _cap_rows(await _match_by_name(_query, name_filter), max_rows)
    # Great-grandparent id: stamped in Python so it's correct even under a
    # caller-supplied `fields` override. Only when account_id is the endpoint
    # root — scoped by campaign_id/adset_id the caller may not know it, and
    # stamping None would overwrite whatever Meta returned.
    if account_id:
        for row in res.get("data") or []:
            if isinstance(row, dict):
                row["account_id"] = account_id
    return res


async def get_qc_details(token: str, account_id: str, limit: int = 1000) -> dict:
    """Fetch all campaigns, ad sets and ads for an account as a nested tree.

    Account-level edges only (no per-campaign loops). Reuses get_campaigns /
    get_adsets / get_ads, following each one's next_cursor (paging.cursors.after)
    until it is null, then stitches them into a hierarchy:

        account -> campaigns[] -> adsets[] -> ads[]

      1 call  -> account name
      N calls -> campaigns edge, paginated until next_cursor is null
      M calls -> adsets edge, paginated
      K calls -> ads edge, paginated

    Ads are grouped under their adset_id and adsets under their campaign_id.
    Any adset whose campaign / ad whose adset isn't present is collected into
    top-level orphan_adsets / orphan_ads so nothing is silently dropped.
    """
    # Status filter applied to campaigns, adsets, and ads
    QC_STATUS_FILTER = ["ACTIVE", "PAUSED", "ARCHIVED", "IN_PROCESS", "WITH_ISSUES"]

    acct = await get_account_info(token, account_id)
    if acct.get("error"):
        return acct
    account_name = acct.get("name", "")

    async def _collect(fetch) -> tuple[list, dict | None]:
        rows: list = []
        after: str | None = None
        while True:
            res = await fetch(after)
            if res.get("error"):
                return rows, res
            rows.extend(res.get("data") or [])
            after = res.get("next_cursor")
            if not after:
                break
        return rows, None

    # ── Fetch campaigns: using QC_STATUS_FILTER ──────────────────────────────
    campaign_rows, err = await _collect(
        lambda after: get_campaigns(
            token, account_id, limit=limit,
            status_filter=QC_STATUS_FILTER,
            after=after,
            # Tree only needs these — skip budgets/timestamps to stay light.
            fields="id,name,status,effective_status,objective",
        )
    )
    if err:
        return err

    adset_rows, err = await _collect(
        lambda after: get_adsets(
            token, limit=limit, account_id=account_id, after=after,
            # Tree only needs these — skip `targeting` etc. to stay under Meta's
            # response-size cap (re-fetched per-adset later during the QC run).
            fields="id,name,status,effective_status,campaign_id",
        )
    )
    if err:
        return err
    ad_rows, err = await _collect(
        lambda after: get_ads(
            token, account_id, limit=limit, after=after,
            # Tree only needs these — skip the nested creative{...} block.
            fields="id,name,status,effective_status,adset_id",
        )
    )
    if err:
        return err

    # ── Build leaf ads, grouped by their adset_id ────────────────────────────
    ads_by_adset: dict = {}
    for a in ad_rows:
        ads_by_adset.setdefault(a.get("adset_id"), []).append({
            "id": a.get("id"),
            "name": a.get("name"),
            "status": a.get("status"),
            "effective_status": a.get("effective_status"),
            "adset_id": a.get("adset_id"),
        })

    # ── Build adsets (with their ads), grouped by campaign_id ────────────────
    adsets_by_campaign: dict = {}
    for a in adset_rows:
        adset_id = a.get("id")
        adsets_by_campaign.setdefault(a.get("campaign_id"), []).append({
            "id": adset_id,
            "name": a.get("name"),
            "status": a.get("status"),
            "effective_status": a.get("effective_status"),
            "campaign_id": a.get("campaign_id"),
            "ads": ads_by_adset.pop(adset_id, []),
        })

    # ── Build campaigns with their adsets ────────────────────────────────────
    campaigns = [
        {
            "id": c.get("id"),
            "name": c.get("name"),
            "status": c.get("status"),
            "effective_status": c.get("effective_status"),
            "objective": c.get("objective"),
            "account_name": account_name,
            "adsets": adsets_by_campaign.pop(c.get("id"), []),
        }
        for c in campaign_rows
    ]

    # ── Orphans: adsets with no parent campaign, ads with no parent adset ────
    orphan_adsets = [a for rows in adsets_by_campaign.values() for a in rows]
    orphan_ads = [a for rows in ads_by_adset.values() for a in rows]

    # ── Campaign counts per status — both configured and effective ──────────
    campaigns_by_status: dict = {}
    campaigns_by_effective_status: dict = {}
    for c in campaigns:
        status = c.get("status") or "UNKNOWN"
        campaigns_by_status[status] = campaigns_by_status.get(status, 0) + 1
        eff = c.get("effective_status") or "UNKNOWN"
        campaigns_by_effective_status[eff] = campaigns_by_effective_status.get(eff, 0) + 1

    # Summary log
    status_str = ", ".join(f"{k}: {v}" for k, v in sorted(campaigns_by_status.items()))
    logger.info(
        "get_qc_details account=%s total_campaigns=%d status_breakdown=[%s]",
        account_id, len(campaigns), status_str,
    )

    result = {
        "account_id": account_id,
        "account_name": account_name,
        "campaigns": campaigns,
        "counts": {
            "campaigns": len(campaigns),
            "campaigns_by_status": campaigns_by_status,
            "campaigns_by_effective_status": campaigns_by_effective_status,
            "adsets": len(adset_rows),
            "ads": len(ad_rows),
        },
    }
    if orphan_adsets:
        result["orphan_adsets"] = orphan_adsets
    if orphan_ads:
        result["orphan_ads"] = orphan_ads
    return result


def _tree_row(row: Any) -> Any:
    """`adsets` / `ads` summaries → plain `adset_count` / `ad_count`."""
    if not isinstance(row, dict):
        return row
    for edge, key in (("adsets", "adset_count"), ("ads", "ad_count")):
        blob = row.pop(edge, None)
        if isinstance(blob, dict):
            total = (blob.get("summary") or {}).get("total_count")
            if total is not None:
                row[key] = total
    return row


async def get_tree_page(token: str, account_id: str, level: str, *,
                        campaign_id: str | None = None, adset_id: str | None = None,
                        after: str | None = None, limit: int = TREE_PAGE_DEFAULT_LIMIT,
                        name_filter: str | None = None,
                        statuses: list[str] | None = None,
                        all_pages: bool = False) -> dict:
    """One page of one level of an account's campaign tree, with a cursor.

    The lazy counterpart of get_qc_details, for pickers that load campaigns as
    the user scrolls and children as a node is opened, instead of the whole
    account up front (79 s on a 1,019-campaign account, almost all of it ads).

    The edge is the narrowest one given: an ad set's ads, a campaign's ad sets or
    ads, else the account's. `name_filter` matches a name (CONTAIN); when it is all
    digits it ALSO matches that exact id — "6519493" still finds
    "C6519493_IN_…", as the full-tree picker's search did. `statuses` narrows campaigns to those effective statuses
    (instead of the tree's default set). `all_pages` follows the cursor to the
    end — for the child levels, where one campaign's ad sets are a short list
    worth having whole.

    Returns {data, next_cursor, total_count}; next_cursor is None at the end.
    """
    if level == "campaign":
        edge = f"{account_id}/campaigns"
    elif level == "adset":
        edge = f"{campaign_id}/adsets" if campaign_id else f"{account_id}/adsets"
    else:
        edge = (f"{adset_id}/ads" if adset_id
                else f"{campaign_id}/ads" if campaign_id else f"{account_id}/ads")

    params: dict = {"fields": TREE_FIELDS[level], "limit": limit, "summary": "total_count"}
    if level == "campaign":
        params["effective_status"] = json.dumps(statuses or TREE_CAMPAIGN_STATUSES)
    if after:
        params["after"] = after
    q = (name_filter or "").strip()
    if q:
        params["filtering"] = json.dumps([{"field": "name", "operator": "CONTAIN", "value": q}])

    res = await _get(edge, token, params)
    if not isinstance(res, dict) or res.get("error"):
        return res
    paging = res.get("paging") or {}
    next_cursor = (paging.get("cursors") or {}).get("after") if paging.get("next") else None
    if all_pages and next_cursor:
        res = await _drain(res, token)
        if not isinstance(res, dict) or res.get("error"):
            return res
        next_cursor = None
    rows = list(res.get("data") or [])
    total = (res.get("summary") or {}).get("total_count")

    # All digits: the exact id too. Graph filtering cannot OR two fields, so it is
    # a second read — once, with the first page (later pages scroll the name hits).
    if q.isdigit() and not after:
        id_params = {**params, "filtering": json.dumps([{"field": "id", "operator": "IN", "value": [q]}])}
        id_params.pop("after", None)
        by_id = await _get(edge, token, id_params)
        if not isinstance(by_id, dict) or by_id.get("error"):
            return by_id
        have = {str(r.get("id")) for r in rows}
        extra = [r for r in (by_id.get("data") or []) if str(r.get("id")) not in have]
        rows = extra + rows
        if total is not None:
            total += len(extra)

    return {
        "data": [_tree_row(r) for r in rows],
        "next_cursor": next_cursor,
        "total_count": total,
        "partial": bool(res.get("partial")),
    }


async def create_ad(
    token: str,
    account_id: str,
    name: str,
    adset_id: str,
    creative_id: str,
    status: str = "PAUSED",
    bid_amount: int | None = None,
    tracking_specs: list | None = None,
) -> dict:
    ikey = _idempotency_key(account_id, adset_id, creative_id, name)
    logger.info("create_ad idempotency_key=%s account=%s adset=%s name=%s", ikey, account_id, adset_id, name)
    data: dict = {
        "name": name,
        "adset_id": adset_id,
        "creative": json.dumps({"creative_id": creative_id}),
        "status": status,
    }
    if bid_amount is not None:
        data["bid_amount"] = str(bid_amount)
    if tracking_specs:
        data["tracking_specs"] = json.dumps(tracking_specs)
    logger.info("create_ad payload=%s", json.dumps(data))
    return await _post(f"{account_id}/ads", token, data)


async def get_ad_details(token: str, ad_id: str) -> dict:
    return await _get(
        ad_id,
        token,
        {
            # account_id: great-grandparent — only ad_id is available as an
            # argument here, so it has to come from the Graph API response.
            "fields": (
                "id,name,status,effective_status,adset_id,campaign_id,account_id,"
                "creative{id,name,body,title,image_url,thumbnail_url,"
                "effective_object_story_id,call_to_action_type},"
                "created_time,updated_time,bid_amount"
            )
        },
    )


async def get_custom_audience(token: str, audience_id: str) -> dict:
    """Read a Custom Audience's status, retention window and approximate size."""
    return await _get(
        audience_id,
        token,
        {
            "fields": (
                "id,name,subtype,operation_status,delivery_status,retention_days,"
                "approximate_count_lower_bound,"
                "approximate_count_upper_bound,"
                # Access, for an audience another business shared in.
                # sharing_status.status is SHARED / IN_PROGRESS / NOT_SHARED, and
                # NULL for an audience this business owns — Meta only fills it
                # where a sharing agreement exists.
                "permission_for_actions,sharing_status"
            )
        },
    )






async def get_lead_form(token: str, form_id: str) -> dict:
    """Read a Lead (Instant) Form's status and privacy policy."""
    return await _get(
        form_id,
        token,
        {
            "fields": (
                "id,name,status,privacy_policy_url,legal_content,"
                "follow_up_action_url,page_id,questions"
            )
        },
    )


async def get_lead_forms(token: str, page_id: str) -> dict:
    """List Instant Forms on a Page (`/{page-id}/leadgen_forms`).

    The leadgen_forms edge is PAGE-SCOPED — a user token returns
    ``(#190) This method must be called with a Page Access Token``. Exchange
    via /me/accounts first (same pattern as page insights / PBIA).
    """
    page_token, err = await _get_page_token(token, page_id)
    if err or not page_token:
        return err or {
            "error": {
                "message": (
                    f"Could not get a Page Access Token for page {page_id}. "
                    "Confirm the connected Meta user administers this Page."
                ),
                "code": "NO_PAGE_TOKEN",
                "type": "auth",
            }
        }
    # PAGED, and with no ceiling — see `_get_all`. This used to ask for
    # `limit: 50` and return only that first page, so a Page with more than 50
    # Instant Forms reported every form past the 50th as "not available on
    # <account>" and a perfectly good lead ad was rejected because its form sat
    # further down the list (live 2026-09-17: form 1350999386769561 sits at
    # position 258 of 680 on page 639847262548270). Forms accumulate and are
    # only ever archived, never deleted, so any long-lived Page crosses 50
    # eventually and this hit every such account.
    rows = await _get_all(
        f"{page_id}/leadgen_forms", page_token,
        {"fields": "id,name,status,locale,created_time"},
    )
    if isinstance(rows, dict) and rows.get("error"):
        return rows
    return {"forms": rows.get("data") or []}


async def get_adset_delivery_estimate(token: str, adset_id: str) -> dict:
    """Estimated audience size (MAU bounds) for an existing ad set's targeting.

    Uses the ad set's own saved targeting + optimization, so no targeting_spec
    is needed. Returns Meta's delivery_estimate edge (estimate_mau_lower_bound,
    estimate_mau_upper_bound, estimate_dau, estimate_ready).
    """
    return await _get(f"{adset_id}/delivery_estimate", token, {})


async def get_ad_images(token: str, account_id: str, hashes: list) -> dict:
    """Width/height (+ url) for ad images, looked up by hash on the account."""
    if account_id and not str(account_id).startswith("act_"):
        account_id = f"act_{account_id}"
    # Paged: the edge returns 25 per page, so more than 25 hashes were clipped.
    return await _get_all(
        f"{account_id}/adimages",
        token,
        {
            "hashes": json.dumps(hashes or []),
            "fields": (
                "hash,width,height,original_width,original_height,"
                "url,name,permalink_url"
            ),
        },
    )


async def bulk_get_post_content(token: str, story_ids: list) -> dict:
    """The actual content of existing Page posts an ad boosts
    (creative.effective_object_story_id) — a "boosted existing post" ad has no
    object_story_spec at all, so this is the only way to recover its message,
    image/video and link for a read-back.

    Requires a PAGE access token, not the ad account's own user token — the
    user token fails with "(#10) This endpoint requires the
    'pages_read_engagement' permission or the 'Page Public Content Access'
    feature" even when that permission is granted; a page token for the SAME
    page succeeds immediately (live-verified 2026-09-12). One /me/accounts
    call maps every page this user manages, so N posts across M pages costs
    1 + M batch calls, not N — the same batching contract as the other
    bulk_get_* readers, just grouped by page instead of chunked flatly,
    because each page needs its own token.

    `attachments{media,url,type,title,description}` — NOT the older flat
    `link`/`full_picture` fields, which 400 with "deprecate_post_aggregated
    _fields_for_attachement is deprecated for versions v3.3 and higher"
    (live-verified 2026-09-12).
    """
    story_ids = [str(s) for s in story_ids if s]
    if not story_ids:
        return {}

    accounts = await _get_all(ME_ACCOUNTS_PATH, token, {"fields": "id,access_token"}, page_size=200)
    if "error" in accounts:
        return {sid: accounts for sid in story_ids}
    page_tokens = {str(p["id"]): p.get("access_token")
                   for p in accounts.get("data", []) if p.get("access_token")}

    by_page: dict[str, list[str]] = {}
    for sid in story_ids:
        page_id, _, post_id = sid.partition("_")
        if not page_id or not post_id:
            by_page.setdefault("", []).append(sid)
            continue
        by_page.setdefault(page_id, []).append(sid)

    fields = "id,message,permalink_url,attachments{media,url,type,title,description}"
    out: dict = {}
    for page_id, ids in by_page.items():
        page_token = page_tokens.get(page_id)
        if not page_id or not page_token:
            for sid in ids:
                out[sid] = _make_error(
                    f"No page token for the page behind {sid!r} — either the "
                    f"story id is malformed or this user does not manage that "
                    f"page, so its post content cannot be read back.",
                    "PAGE_TOKEN_NOT_FOUND",
                )
            continue
        for start in range(0, len(ids), 50):
            chunk = ids[start:start + 50]
            raw = await _batch(page_token, [
                {"method": "GET", "relative_url": f"{sid}?fields={fields}"} for sid in chunk
            ])
            for sid, r in zip(chunk, raw):
                try:
                    out[sid] = json.loads(r.get("body") or "{}")
                except (TypeError, ValueError):
                    out[sid] = _make_error(f"Could not parse response for {sid}", "PARSE_ERROR")
    return out


# ---------------------------------------------------------------------------
# Page Insights
# ---------------------------------------------------------------------------

async def get_video(token: str, video_id: str) -> dict:
    """A video's length (seconds) and format renditions (width/height)."""
    return await _get(
        video_id,
        token,
        {"fields": "id,title,length,format,created_time,status,picture,thumbnails"},
    )


async def bulk_get_videos(token: str, video_ids: list) -> dict:
    """get_video for many ids in one batch: {video_id: {...} | {"error": ...}}."""
    fields = "id,title,length,format,created_time,status,picture,thumbnails"
    return await _batch_read(token, list(video_ids), fields, "id,title,length,format,created_time,status")


async def resolve_video_thumbnail_hash(
    token: str,
    account_id: str,
    video_id: str,
    *,
    attempts: int = 6,
    delay: float = 2.0,
) -> dict:
    """Fetch Meta-generated thumbnails for video_id and upload one as ad image.

    video_data requires image_hash or image_url. FB CDN picture URLs often fail
    as image_url, so we download a thumbnail and upload → image_hash.
    Returns {image_hash} or an error envelope.

    Polls, because Meta has not generated thumbnails the instant a video is
    uploaded. The retry used to sit on the image_url fallback instead, so a
    freshly uploaded video always gave up here and took the path Meta rejects.
    """
    last: dict | None = None
    for attempt in range(attempts):
        if attempt:
            await asyncio.sleep(delay)
        got = await _thumbnail_hash_once(token, account_id, video_id)
        if isinstance(got, dict) and got.get("image_hash"):
            return got
        last = got
        # Retry ONLY while Meta has not generated a thumbnail yet. A frame we
        # found but could not fetch or upload will fail the same way six times
        # over, and each try can hold a 60s download — the wait would be minutes.
        if ((got or {}).get("error") or {}).get("code") != "NO_VIDEO_THUMBNAIL":
            break
    return last or _make_error(
        "No thumbnail available for this video yet.",
        "NO_VIDEO_THUMBNAIL", "validation")


async def _thumbnail_hash_once(
    token: str,
    account_id: str,
    video_id: str,
) -> dict:
    """One attempt: read the video's thumbnails, download one, upload it."""
    info = await get_video(token, video_id)
    if isinstance(info, dict) and info.get("error"):
        return info

    candidates: list[str] = []
    thumbs = (info or {}).get("thumbnails") or {}
    data = thumbs.get("data") if isinstance(thumbs, dict) else None
    if isinstance(data, list):
        # Prefer preferred/is_preferred thumbnails, then highest width.
        def _rank(t: dict) -> tuple:
            return (
                0 if t.get("is_preferred") else 1,
                -(int(t.get("width") or 0)),
            )
        for t in sorted((x for x in data if isinstance(x, dict)), key=_rank):
            uri = t.get("uri") or t.get("url")
            if uri:
                candidates.append(str(uri))
    picture = (info or {}).get("picture")
    if picture:
        candidates.append(str(picture))
    for fmt in (info or {}).get("format") or []:
        if isinstance(fmt, dict) and fmt.get("picture"):
            candidates.append(str(fmt["picture"]))

    # Dedupe preserving order
    seen: set[str] = set()
    urls: list[str] = []
    for u in candidates:
        if u and u not in seen:
            seen.add(u)
            urls.append(u)

    if not urls:
        return _make_error(
            "No thumbnail available for this video yet — wait for Meta to finish "
            "processing, or provide video_thumbnail_url / an image_hash.",
            "NO_VIDEO_THUMBNAIL",
            "validation",
        )

    last_err: dict | None = None
    for url in urls[:3]:
        try:
            async with httpx.AsyncClient(timeout=60, follow_redirects=True) as client:
                resp = await client.get(url)
            if resp.status_code >= 400 or not resp.content:
                last_err = _make_error(
                    f"Could not download video thumbnail (HTTP {resp.status_code})",
                    "THUMBNAIL_DOWNLOAD_FAILED",
                    "api",
                )
                continue
            mime = (resp.headers.get("content-type") or "image/jpeg").split(";")[0]
            if not mime.startswith("image/"):
                mime = "image/jpeg"
            uploaded = await upload_ad_image_bytes(
                token, account_id, resp.content,
                filename=f"thumb_{video_id}.jpg", mime=mime,
            )
            if isinstance(uploaded, dict) and uploaded.get("image_hash"):
                logger.info(
                    "resolve_video_thumbnail_hash video=%s → image_hash=%s",
                    video_id, uploaded["image_hash"],
                )
                return {"image_hash": uploaded["image_hash"], "source_url": url}
            last_err = uploaded if isinstance(uploaded, dict) else _make_error(
                str(uploaded), "THUMBNAIL_UPLOAD_FAILED", "api",
            )
        except Exception as exc:
            logger.warning("resolve_video_thumbnail_hash failed url=%s: %s", url, exc)
            last_err = _make_error(str(exc), "THUMBNAIL_RESOLVE_FAILED", "internal")

    return last_err or _make_error(
        "Could not resolve a thumbnail for this video",
        "NO_VIDEO_THUMBNAIL",
        "api",
    )


_VIDEO_URL_MAX_BYTES = 200 * 1024 * 1024  # 200 MB — keep under Meta advideos practical limits
_VIDEO_EXT_MIME = {
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".m4v": "video/mp4",
    ".avi": "video/x-msvideo",
    ".webm": "video/webm",
}


def _video_filename_and_mime(file_url: str, content_type: str | None = None) -> tuple[str, str]:
    from urllib.parse import unquote, urlparse
    path = unquote(urlparse(file_url).path or "")
    base = path.rsplit("/", 1)[-1] or "video.mp4"
    if "." not in base:
        base = f"{base}.mp4"
    ext = "." + base.rsplit(".", 1)[-1].lower()
    mime = (content_type or "").split(";")[0].strip().lower()
    if not mime.startswith("video/"):
        mime = _VIDEO_EXT_MIME.get(ext, "video/mp4")
    return base, mime


# An ad cannot use a video Meta is still transcoding ("Video not ready for use in
# an ad", live 2026-09-18), so the id alone is not permission to proceed.
_VIDEO_READY_TIMEOUT = 150          # seconds; short clips are usually ready in <30
_VIDEO_READY_POLL = 3


async def _await_video_ready(token: str, video_id: str,
                             timeout: int = _VIDEO_READY_TIMEOUT) -> dict | None:
    """None when usable or unknowable, an error dict when Meta failed it.

    On timeout it proceeds, so a slow transcode degrades to Meta's own message.
    """
    deadline = time.monotonic() + timeout
    url = f"{GRAPH_BASE}/{video_id}"
    while True:
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                resp = await client.get(
                    url, params={"fields": "status"},
                    headers={"Authorization": f"Bearer {token}"})
            status = ((resp.json() or {}).get("status") or {}).get("video_status")
        except Exception as exc:                                  # noqa: BLE001
            logger.warning("video %s: could not read processing status (%s); "
                           "proceeding", video_id, exc)
            return None
        if status == "ready":
            return None
        if status == "error":
            return _make_error(
                f"Meta could not process video {video_id}. Re-encode it "
                f"(H.264/AAC, MP4) and try again.", "VIDEO_PROCESSING_FAILED", "api")
        if time.monotonic() >= deadline:
            logger.warning("video %s still %r after %ss — proceeding; Meta will "
                           "reject the ad if it is still not ready",
                           video_id, status, timeout)
            return None
        await asyncio.sleep(_VIDEO_READY_POLL)


async def upload_ad_video_bytes(
    token: str,
    account_id: str,
    video_bytes: bytes,
    filename: str,
    mime: str,
    title: str | None = None,
) -> dict:
    """Multipart upload of video bytes to act_…/advideos (same path as Drive)."""
    url = f"{GRAPH_BASE}/{account_id}/advideos"
    data = {"access_token": token, "title": title or filename}
    try:
        async with httpx.AsyncClient(timeout=300) as client:
            resp = await client.post(
                url,
                data=data,
                files={"source": (filename, video_bytes, mime)},
            )
    except httpx.TimeoutException:
        return _make_error(
            "Timed out uploading video bytes to Meta",
            "TIMEOUT",
            "internal",
        )
    except httpx.RequestError as exc:
        return _make_error(f"Network error uploading video: {exc}", "NETWORK_ERROR", "internal")
    try:
        result = resp.json()
    except Exception:
        return _make_error(resp.text[:500], str(resp.status_code), "api")
    if isinstance(result, dict) and result.get("error"):
        return result
    if isinstance(result, dict) and result.get("id"):
        failed = await _await_video_ready(token, str(result["id"]))
        return failed or {"video_id": result["id"], "id": result["id"]}
    return result if isinstance(result, dict) else {"error": str(result)}


async def upload_ad_video_from_url(
    token: str,
    account_id: str,
    file_url: str,
    name: str | None = None,
) -> dict:
    """Upload a public video URL into the ad account.

    1) Prefer Meta's file_url (https) — Meta fetches the file itself.
    2) On fetch failure (common: code 389 / blocked CDN), VenXR downloads the
       file and uploads bytes via multipart ``source`` (same as Drive).
    """
    if not file_url or not str(file_url).lower().startswith("http"):
        return _make_error(
            "video_url must be a public http:// or https:// video file URL "
            "(direct .mp4/.mov link — not a landing page).",
            "INVALID_URL",
            "validation",
        )

    # Meta's crawler often rejects plain http; upgrade when possible.
    fetch_url = file_url
    if fetch_url.lower().startswith("http://"):
        fetch_url = "https://" + fetch_url[len("http://"):]
        logger.info("upload_ad_video_from_url upgraded http→https: %s", fetch_url)

    advideos = f"{GRAPH_BASE}/{account_id}/advideos"
    payload: dict = {"file_url": fetch_url, "access_token": token}
    if name:
        payload["name"] = name
        payload["title"] = name

    logger.info("upload_ad_video_from_url account=%s file_url=%s (Meta fetch)", account_id, fetch_url)
    meta_err: dict | None = None
    try:
        async with httpx.AsyncClient(timeout=300) as client:
            resp = await client.post(advideos, data=payload)
        try:
            data = resp.json()
        except Exception:
            data = {"error": {"message": resp.text[:500], "code": str(resp.status_code)}}
        if isinstance(data, dict) and data.get("id") and not data.get("error"):
            failed = await _await_video_ready(token, str(data["id"]))
            return failed or {"video_id": data["id"], "id": data["id"]}
        meta_err = data if isinstance(data, dict) else {"error": str(data)}
        logger.warning(
            "upload_ad_video_from_url Meta file_url failed; falling back to download+upload: %s",
            meta_err.get("error") if isinstance(meta_err, dict) else meta_err,
        )
    except httpx.TimeoutException:
        logger.warning("upload_ad_video_from_url Meta file_url timed out; falling back to download+upload")
        meta_err = _make_error("Meta timed out fetching video URL", "TIMEOUT", "api")
    except httpx.RequestError as exc:
        logger.warning("upload_ad_video_from_url Meta file_url network error: %s; falling back", exc)
        meta_err = _make_error(f"Network error (Meta fetch): {exc}", "NETWORK_ERROR", "api")

    # Fallback: we fetch the file (often works when Meta's crawler cannot) and
    # upload bytes — mirrors Drive → Meta video upload.
    logger.info("upload_ad_video_from_url downloading %s for byte upload", fetch_url)
    try:
        async with httpx.AsyncClient(
            timeout=300,
            follow_redirects=True,
            headers={"User-Agent": "VenXR-MetaVideoUpload/1.0"},
        ) as client:
            async with client.stream("GET", fetch_url) as r:
                if r.status_code >= 400:
                    msg = (
                        f"Could not download video_url (HTTP {r.status_code}). "
                        "Use a direct public https .mp4/.mov link that Meta and our servers can both reach, "
                        "or upload via Google Drive / an existing video_id."
                    )
                    if isinstance(meta_err, dict) and meta_err.get("error"):
                        return meta_err
                    return _make_error(msg, "VIDEO_DOWNLOAD_FAILED", "validation")
                cl = r.headers.get("content-length")
                if cl and cl.isdigit() and int(cl) > _VIDEO_URL_MAX_BYTES:
                    return _make_error(
                        f"Video is too large ({int(cl)} bytes). Max supported via URL is "
                        f"{_VIDEO_URL_MAX_BYTES} bytes — use Drive or a smaller file.",
                        "VIDEO_TOO_LARGE",
                        "validation",
                    )
                chunks: list[bytes] = []
                total = 0
                async for chunk in r.aiter_bytes():
                    total += len(chunk)
                    if total > _VIDEO_URL_MAX_BYTES:
                        return _make_error(
                            f"Video exceeds {_VIDEO_URL_MAX_BYTES} byte limit for URL upload. "
                            "Use Google Drive or a smaller file.",
                            "VIDEO_TOO_LARGE",
                            "validation",
                        )
                    chunks.append(chunk)
                video_bytes = b"".join(chunks)
                content_type = r.headers.get("content-type")
    except httpx.TimeoutException:
        return _make_error(
            "Timed out downloading video_url. Try Drive upload or a smaller/faster host.",
            "TIMEOUT",
            "internal",
        )
    except httpx.RequestError as exc:
        if isinstance(meta_err, dict) and meta_err.get("error"):
            # Prefer Meta's user-facing 389 message when our download also fails.
            return meta_err
        return _make_error(
            f"Could not download video_url: {exc}. "
            "Use a direct public https video file, Drive, or video_id.",
            "VIDEO_DOWNLOAD_FAILED",
            "validation",
        )

    if not video_bytes:
        return _make_error("Downloaded video_url was empty.", "VIDEO_DOWNLOAD_FAILED", "validation")

    filename, mime = _video_filename_and_mime(fetch_url, content_type)
    logger.info(
        "upload_ad_video_from_url uploading %d bytes as %s (%s)",
        len(video_bytes), filename, mime,
    )
    uploaded = await upload_ad_video_bytes(
        token, account_id, video_bytes, filename, mime, title=name or filename,
    )
    if isinstance(uploaded, dict) and uploaded.get("error") and isinstance(meta_err, dict):
        # Surface Meta's original fetch error if byte upload also failed.
        logger.error("upload_ad_video_from_url byte upload failed: %s", uploaded)
    return uploaded

async def bulk_get_ad_details(token: str, ad_ids: list) -> dict:
    fields = (
        "id,name,status,effective_status,adset_id,campaign_id,account_id,"
        # object_story_spec carries the link, primary text, headline, image hash
        # and a carousel's child_attachments; asset_feed_spec is the
        # Dynamic-creative equivalent. Without these every creative column in a
        # read-back sheet comes out empty.
        # instagram_actor_id: the ad's own pinned Instagram identity
        # (compile_meta.py's instagram_page_id field, emits as
        # creative.object_story_spec.instagram_actor_id) — still readable
        # under its pre-v22.0 name.
        # facebook_branded_content / instagram_branded_content: Partnership
        # Ads sponsor tagging (compile_meta.py's partnership_ad_type /
        # partnership_sponsor_page_id / partnership_instagram_sponsor_id) —
        # live-verified 2026-09-12, a real ad carried both simultaneously.
        "creative{id,name,body,title,image_url,thumbnail_url,"
        "effective_object_story_id,call_to_action_type,"
        "object_story_spec,asset_feed_spec,image_hash,video_id,"
        "link_url,product_set_id,instagram_actor_id,instagram_user_id,"
        "facebook_branded_content,instagram_branded_content,"
        # A partnership ad's source: the creator's Instagram post, and the CTA
        # with its link (an Instagram-post creative carries no object_story_spec
        # to read the link from). The copy rebuilds from these, not from the
        # auto-made Page post, which the creator has not permitted.
        "source_instagram_media_id,call_to_action,"
        # Multi-advertiser ads (OPT_IN / OPT_OUT). Unread, a copy left the cell
        # blank and Meta's default switched it ON for an original that was OFF.
        "generative_asset_spec,contextual_multi_ads,"
        # URL Parameters and Advantage+ creative enhancements. Unread, the copy
        # dropped the tracking parameters and left enhancements to Meta's
        # defaults, several of which are ON.
        "url_tags,degrees_of_freedom_spec},"
        "created_time,updated_time,bid_amount,display_sequence"
    )
    core = ("id,name,status,effective_status,adset_id,campaign_id,account_id,"
            "creative{id,name,body,title,image_url,thumbnail_url,"
            "effective_object_story_id,call_to_action_type},"
            "created_time,updated_time,bid_amount")
    return await _batch_read(token, list(ad_ids), fields, core)


async def update_ad(
    token: str,
    ad_id: str,
    name: str | None = None,
    status: str | None = None,
    bid_amount: int | None = None,
) -> dict:
    data: dict = {}
    if name:
        data["name"] = name
    if status:
        data["status"] = status
    if bid_amount is not None:
        data["bid_amount"] = str(bid_amount)
    if not data:
        return _make_error(NO_UPDATE_FIELDS, "NO_UPDATE_FIELDS", "validation")
    result = await _post(ad_id, token, data)
    if "error" not in result:
        result["confirmation_link"] = (
            f"https://www.facebook.com/adsmanager/manage/ads?selected_ad_id={ad_id}"
        )
    return result


# ---------------------------------------------------------------------------
# Ad Creatives
# ---------------------------------------------------------------------------

async def get_creative_details(token: str, creative_id: str) -> dict:
    """Fetch a single creative by ID to determine its type (VIDEO vs PHOTO/SHARE)."""
    return await _get(
        creative_id,
        token,
        {"fields": "id,name,object_type,object_story_spec,asset_feed_spec,image_hash,thumbnail_url"},
    )


async def get_ad_creatives(token: str, ad_id: str) -> dict:
    res = await _get_all(
        f"{ad_id}/adcreatives",
        token,
        {
            "fields": (
                "id,name,body,title,image_url,thumbnail_url,"
                "object_story_spec,call_to_action_type,"
                "effective_object_story_id,image_hash,contextual_multi_ads,url_tags,"
                "asset_feed_spec,degrees_of_freedom_spec"
            )
        },
    )
    # Parent-id stamping: a creative has no reverse ad_id field on Meta's own
    # AdCreative node (it's an account-level object that can be reused across
    # multiple ads), so this can't be requested via `fields=` — but ad_id IS
    # already known here, since this queries the AD's /adcreatives edge.
    # get_ad_image (below) already does this exact stamp by hand; doing it
    # here too means every caller of get_ad_creatives gets it, not just that
    # one code path.
    for row in res.get("data") or []:
        if isinstance(row, dict):
            row["ad_id"] = ad_id
    return res


async def bulk_get_ad_creatives(token: str, ad_ids: list) -> dict:
    fields = (
        "id,name,body,title,image_url,thumbnail_url,"
        "object_story_spec,call_to_action_type,"
        "effective_object_story_id,image_hash,contextual_multi_ads,url_tags,"
        "asset_feed_spec,degrees_of_freedom_spec"
    )
    requests = [
        {"method": "GET", "relative_url": f"{ad_id}/adcreatives?fields={fields}"}
        for ad_id in ad_ids
    ]
    raw = await _batch(token, requests)
    out: dict = {}
    for ad_id, r in zip(ad_ids, raw):
        parsed = json.loads(r["body"]) if r["code"] == 200 else {"error": json.loads(r["body"])}
        # Same parent-id stamp as get_ad_creatives above, applied per ad_id key.
        for row in parsed.get("data") or []:
            if isinstance(row, dict):
                row["ad_id"] = ad_id
        out[ad_id] = parsed
    return out


def _normalize_tel(phone: str) -> str:
    """Normalize a user-typed phone number to a `tel:+<digits>` URI for a
    CALL_NOW creative. Keeps a leading + and strips spaces, dashes, parens.
    e.g. '+91 99999-99999' / '0091 9999999999' → 'tel:+919999999999'."""
    s = str(phone).strip()
    if s.startswith("tel:"):
        s = s[len("tel:"):]
    digits = "".join(ch for ch in s if ch.isdigit())
    if s.startswith("+") or s.startswith("00"):
        if s.startswith("00"):
            digits = digits[2:]
    return f"tel:+{digits}"


async def create_ad_creative(
    token: str,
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
    call_to_action_type: str = "LEARN_MORE",
    instagram_actor_id: str | None = None,
    use_page_backed_instagram: bool = False,
    copy_config: dict | None = None,
    dynamic_creative_spec: dict | None = None,
    carousel_cards: list | None = None,
    call_phone_number: str | None = None,
    lead_gen_form_id: str | None = None,
    call_to_action_types: list | None = None,
    product_set_id: str | None = None,
    catalog_format: str | None = None,
    object_story_id: str | None = None,
    link_caption: str | None = None,
    contextual_multi_ads: dict | None = None,
    placement_assets: dict | None = None,
    add_music: bool | None = None,
    ai_disclosure: bool | None = None,
    creative_features_spec: dict | None = None,
    template_url_spec: dict | None = None,
    applink_treatment: str | None = None,
    deep_link_url: str | None = None,
    object_store_urls: list | None = None,
    source_instagram_media_id: str | None = None,
    facebook_branded_content: dict | None = None,
    instagram_branded_content: dict | None = None,
) -> dict:
    """
    source_instagram_media_id: build the creative FROM an Instagram post (a
    creator's, for a partnership ad), as Ads Manager does — sent as the brand:
    object_id is the sponsor's (brand's) Page, the branded-content dicts carry
    the brand's ids, and no instagram_user_id. Never the auto-made Page post
    (effective_object_story_id): the creator's permission does not cover it
    ("Branded Content Post Cannot be Boosted Without Permission From The Creator").

    product_set_id: Advantage+ catalog ads (Dynamic Product Ads). Live-verified
    2026-07 (real creative 1755953492092596): product_set_id sits at the TOP
    LEVEL of the creative (sibling to object_story_spec), and
    object_story_spec.template_data uses a fixed "{{product.name}}"
    placeholder plus link/call_to_action — Meta renders the actual per-item
    copy/image from the catalog at delivery time. Only verified alongside an
    app-conversion ad set (promoted_object.variation=PRODUCT_SET_AND_APP); the
    asset_feed_spec ad_formats/optimization_type below are the exact verified
    defaults, not yet exposed as user choices.

    object_story_id: reuse an EXISTING Page post as the creative, instead of
    building one. Format <page_id>_<post_id>. When given it is the only thing
    sent — Meta treats object_story_id and object_story_spec as mutually
    exclusive, so every creative argument is skipped.

    copy_config keys (all optional):
      headline (str), headlines (list), description (str), descriptions (list)

    When headlines/descriptions are set, builds a fuller asset_feed_spec (DCO):
    titles, bodies, images, link_urls, call_to_action_types.

    video_url: public https video file URL — uploaded to /advideos (file_url)
    first, then used as video_id. Prefer an explicit video_id when you already
    have one.

    use_page_backed_instagram: when True and no instagram_actor_id is given, attach
    the Page's Page-Backed Instagram Account as the IG identity so the creative is
    eligible for Instagram placements (required when the ad set includes Instagram
    but the Page has no connected IG account — otherwise Meta rejects the ad with
    "Creative is not eligible for Instagram").
    """
    # ── Reuse an existing Page post ──────────────────────────────────────────
    # The whole creative is {name, object_story_id}: Meta treats object_story_id
    # and object_story_spec as mutually exclusive, so nothing below is built.
    # Live-verified 2026-09-15 via execution_options ["validate_only"] (nothing
    # created) — accepted on its own. NOTE a LEADS ad set still refuses a post
    # that does not already carry an instant form ("Choose or create an instant
    # form for your leads campaign.", subcode 3390001); that is Meta's call to
    # make, since nothing here can know what is attached to the post.
    # Multi-advertiser ads — Ads Manager's checkbox in "Ad setup", under Format.
    # A creative-level enrolment, so it rides on every creative shape below
    # (carousel, video, asset-feed and single image alike) rather than on any one
    # of them. Serialized once here because each branch POSTs its own `data`.
    _cma = json.dumps(contextual_multi_ads) if contextual_multi_ads else None
    # Ads Manager's "Add music" checkbox. Not a creative_features_spec key — Meta
    # sets music through asset_feed_spec.audios: [{"type": "random"}] turns it
    # on, an EMPTY list turns it off (confirmed live 2026-10-12). None leaves
    # Meta's default alone. Compared with `is not None` throughout: [] is falsy.
    _audios = None if add_music is None else ([{"type": "random"}] if add_music else [])
    _music_feed = json.dumps({"audios": _audios}) if _audios is not None else None
    # Ads Manager's "Ad includes media created or edited with AI" checkbox.
    # Undocumented — read back off a live creative (2026-10-12):
    #   generative_asset_spec.transparency_metadata.self_disclosure.enroll_status
    # OPT_IN = disclosed (box ticked), OPT_OUT = not. None leaves Meta's default.
    _gas = (json.dumps({"transparency_metadata": {"self_disclosure": {
        "enroll_status": "OPT_IN" if ai_disclosure else "OPT_OUT"}}})
        if ai_disclosure is not None else None)
    # Advantage+ creative enhancements. One enroll_status per feature, nested
    # under degrees_of_freedom_spec — the single standard_enhancements bundle
    # was removed in Marketing API v22.0. Meta STRIPS features the ad is not
    # eligible for without erroring, so a read-back is the only proof of what
    # actually applied. None leaves Meta's defaults, several of which are OPT_IN.
    _dof = (json.dumps({"creative_features_spec": creative_features_spec})
            if creative_features_spec else None)
    # Ads Manager reads the deep link from the CTA value, catalog creatives from
    # template_url_spec — so write both.
    # "Website and app" ads are refused without a store link on the CREATIVE
    # ("Your ad is missing app store link"), even though the ad set already
    # carries one. app_link_spec is where it belongs: android needs url +
    # package, ios needs url only (live 2026-10-14, act_389064152272022).
    def _app_link_spec(urls: list | None) -> dict:
        spec: dict[str, list] = {}
        for raw in (urls or []):
            url = str(raw or "").strip()
            if not url:
                continue
            if "apple.com" in url.lower():
                spec.setdefault("ios", []).append({"url": url})
                continue
            pkg = re.search(r"[?&]id=([A-Za-z0-9_.]+)", url)
            if pkg:
                spec.setdefault("android", []).append(
                    {"url": url, "package": pkg.group(1)})
        return spec

    _store = _app_link_spec(object_store_urls)

    _deep = str(deep_link_url).strip() if deep_link_url else ""

    def _with_deep_link(cta: dict) -> dict:
        """Add the deep link to a CTA's value."""
        if _deep:
            cta.setdefault("value", {}).update(
                {"android_url": _deep, "ios_url": _deep})
        return cta

    if _deep and not template_url_spec:
        template_url_spec = {"android": {"url": _deep}, "ios": {"url": _deep}}
    # Deep link: per-OS urls + config.app_id, creative level, not in the story spec.
    _tus = json.dumps(template_url_spec) if template_url_spec else None
    # Without this the destination stays web_only and the deep link is ignored.
    _alt = applink_treatment or None

    if source_instagram_media_id:
        # Created AS THE BRAND: object_id is the advertiser's own Page and no
        # instagram_user_id is sent — Meta's partnership-ads guide ("Boost
        # Existing Instagram Media as Partnership Ads"). The creator's Page /
        # Instagram account (what the creative READS back as its identity)
        # were refused live: "Missing Page permission" / "No permission to
        # access this profile" (act_618539056417860, 2026-10-28). The sponsor
        # Page is the brand's Page; page_id only when no sponsor is given.
        _brand_page = ((facebook_branded_content or {}).get("sponsor_page_id")
                       or page_id)
        logger.info("create_ad_creative[instagram_post] name=%s media=%s page=%s",
                    name, source_instagram_media_id, _brand_page)
        _cta = ({"type": call_to_action_type, "value": {"link": link_url}}
                if call_to_action_type and link_url else None)
        return await _post(f"{account_id}/adcreatives", token, {
            "name": name,
            "source_instagram_media_id": str(source_instagram_media_id),
            **({"object_id": str(_brand_page)} if _brand_page else {}),
            **({"call_to_action": json.dumps(_with_deep_link(_cta))} if _cta else {}),
            **({"facebook_branded_content": json.dumps(facebook_branded_content)}
               if facebook_branded_content else {}),
            **({"instagram_branded_content": json.dumps(instagram_branded_content)}
               if instagram_branded_content else {}),
            **({"contextual_multi_ads": _cma} if _cma else {}),
            **({"degrees_of_freedom_spec": _dof} if _dof else {}),
        })

    if object_story_id:
        logger.info("create_ad_creative[existing_post] name=%s object_story_id=%s",
                    name, object_story_id)
        # Multi-advertiser rides on the creative whatever its shape — dropped
        # here, a post-based ad always came out opted IN (Meta's default), even
        # when the sheet said No.
        return await _post(f"{account_id}/adcreatives", token, {
            "name": name, "object_story_id": str(object_story_id),
            **({"contextual_multi_ads": _cma} if _cma else {}),
        })

    if not page_id.isdigit():
        return _make_error(
            f"Invalid page_id '{page_id}' — must be numeric. Call meta_get_account_pages to get it.",
            "INVALID_PAGE_ID",
            "validation",
        )

    # Public video URL → ad-account video_id (creatives need video_id, not a URL).
    if video_url and not video_id:
        uploaded = await upload_ad_video_from_url(
            token, account_id, video_url, name=name,
        )
        if isinstance(uploaded, dict) and uploaded.get("error"):
            return uploaded
        video_id = (uploaded or {}).get("video_id") or (uploaded or {}).get("id")
        if not video_id:
            return _make_error(
                f"Could not upload video from URL: {uploaded}",
                "VIDEO_UPLOAD_FAILED",
                "api",
            )
        logger.info("create_ad_creative uploaded video_url → video_id=%s", video_id)

    # A customization rule naming instagram REQUIRES an Instagram identity: Meta
    # answers an asset feed without one with "Instagram Account Is Missing".
    placement_rules = (placement_assets or {}).get("asset_customization_rules") or []
    needs_instagram = any(
        "instagram" in ((r.get("customization_spec") or {})
                        .get("publisher_platforms") or [])
        for r in placement_rules
    )
    # A single image / video ad that brings its OWN media is an ordinary ad, even
    # under a catalog ad set: Meta accepts it there without a product set (36 such
    # live ads on act_389064152272022, read 2026-10-29). Building it as a
    # single-product catalog ad threw the uploaded media away.
    if (product_set_id and catalog_format in ("single_image", "single_video")
            and (image_hash or image_url or video_id)):
        logger.info("create_ad_creative[catalog] name=%s own media given — plain %s ad, no product set",
                    name, catalog_format)
        product_set_id = None
    # A catalog creative serves wherever the ad set's placements reach, Instagram
    # included, and Meta refuses the AD without an identity: "Instagram Account Is
    # Missing" (live 2026-10-15, act_389064152272022, creative 1723249538773809).
    if product_set_id:
        needs_instagram = True

    # Resolve the Instagram identity for IG-eligible creatives. A caller-supplied
    # instagram_actor_id wins; otherwise fall back to the Page-Backed Instagram
    # Account (Page-as-identity) when requested or when placements demand it.
    if (use_page_backed_instagram or needs_instagram) and not instagram_actor_id:
        # Prefer the Page's REAL connected Instagram account. When a Page has a
        # real IG linked, Meta rejects a Page-Backed Instagram Account as the
        # actor ("The Instagram actor must be an Instagram account that is
        # currently linked to the Page"). Fall back to a PBIA only when the Page
        # has no real IG connected (or instagram_basic isn't granted to read it).
        instagram_actor_id = await _get_page_connected_instagram(token, page_id)
        if instagram_actor_id:
            logger.info("create_ad_creative resolved real connected IG identity=%s", instagram_actor_id)
        else:
            instagram_actor_id = await _get_or_create_pbia(token, page_id)
            logger.info("create_ad_creative resolved page-backed IG identity=%s", instagram_actor_id)

    ikey = _idempotency_key(account_id, page_id, name, link_url)
    logger.info("create_ad_creative idempotency_key=%s account=%s name=%s carousel=%s", ikey, account_id, name, bool(carousel_cards))

    if product_set_id:
        _catalog_cta: dict = {"type": call_to_action_type}
        if call_to_action_type == "CALL_NOW" and call_phone_number:
            # Calls destination for catalog ads — live-verified 2026-07-28
            # (real ad 120253607966240166): same tel: URI shape as the
            # non-catalog CALL_NOW branch below.
            _catalog_cta["value"] = {"link": _normalize_tel(call_phone_number)}
        template_data: dict = {
            "link": link_url,
            "name": "{{product.name}}",
            "call_to_action": _catalog_cta,
        }
        # Primary text. `name` above is the HEADLINE (the {{product.name}}
        # placeholder Meta substitutes per product); `message` is the separate
        # body copy and it must ride INSIDE template_data — live-verified
        # 2026-08-11: template_data.message reads back as the creative's `body`,
        # while a top-level `body` and template_data.description are both
        # silently dropped. Optional: omitted leaves body null, which Meta
        # accepts. Before this, `message` was collected from the user and then
        # discarded here, because this branch never referenced it.
        if message:
            template_data["message"] = message
        object_story_spec = {"page_id": page_id, "template_data": template_data}
        if instagram_actor_id:
            object_story_spec["instagram_user_id"] = instagram_actor_id
        # Single product ad instead of the default carousel/collection: Meta's
        # template_data.format_option (allow-product-video doc). The media is the
        # product's own image or video from the catalog. format_option ALONE —
        # with force_single_link as well Meta refuses the creative:
        # "ObjectStorySpecRedundant; Only one of format_option and
        # force_single_link should be specified" (live 2026-10-15, act_389064152272022).
        single = catalog_format in ("single_image", "single_video")
        if single:
            template_data["format_option"] = catalog_format
        elif image_hash or image_url or video_id:
            # The advertiser's own image or video as the FIRST card, then the
            # products — Ads Manager's static card. Shape read from 357 live ads
            # on act_389064152272022 (2026-10-29): exactly one static_card first,
            # one {{product.name}} card after it, no template-level name. Without
            # it the uploaded media was dropped and the ad (and every copy of
            # one) came out as products only.
            _copy = copy_config or {}
            static: dict = {"link": link_url, "static_card": True,
                            "call_to_action": dict(_catalog_cta)}
            if _copy.get("headline"):
                static["name"] = _copy["headline"]
            if _copy.get("description"):
                static["description"] = _copy["description"]
            if video_id:
                static["video_id"] = str(video_id)
                # A video card needs a cover, same as video_data.
                if video_thumbnail_url and video_thumbnail_url != _SKIP:
                    static["picture"] = video_thumbnail_url
                elif image_hash:
                    static["image_hash"] = image_hash
                else:
                    thumb = await resolve_video_thumbnail_hash(token, account_id, str(video_id))
                    if isinstance(thumb, dict) and thumb.get("image_hash"):
                        static["image_hash"] = thumb["image_hash"]
                    else:
                        return thumb if isinstance(thumb, dict) and thumb.get("error") else _make_error(
                            f"Could not get a cover for video {video_id}", "VIDEO_THUMBNAIL_FAILED", "api")
            elif image_hash:
                static["image_hash"] = image_hash
            else:
                static["picture"] = image_url
            template_data.pop("name")
            template_data["child_attachments"] = [
                static,
                {"link": link_url, "name": "{{product.name}}",
                 "call_to_action": dict(_catalog_cta)},
            ]
            template_data["multi_share_end_card"] = False
        logger.info("create_ad_creative[catalog] name=%s product_set_id=%s format=%s object_story_spec=%s",
                    name, product_set_id, catalog_format or "carousel", json.dumps(object_story_spec))
        data = {
            "name": name,
            "object_story_spec": json.dumps(object_story_spec),
            "product_set_id": product_set_id,
        }
        if not single:
            data["asset_feed_spec"] = json.dumps({
                "ad_formats": ["CAROUSEL", "COLLECTION"],
                "optimization_type": "FORMAT_AUTOMATION",
            })
        return await _post(f"{account_id}/adcreatives", token, data, base=_GRAPH_BASE_V22)

    if carousel_cards:
        # link_data.link is REQUIRED by Meta on a carousel, and an instant-form
        # ad set never supplies one: the rulebook does not even ASK for
        # ad.link_url when destination_type is ON_AD / LEAD_FORM_MESSENGER /
        # LEAD_FROM_IG_DIRECT, because the form IS the destination and Ads
        # Manager shows no URL field there either. The single-image path below
        # has always fallen back to the Page URL for exactly that case; this one
        # did not, so it sent link=null and Meta refused the ad with "The link
        # field is required. Please complete the field to continue ... Fields at
        # fault: link" — live 2026-09-22, a copied carousel lead ad that had
        # passed validation. The same fallback covers a card with no link of its
        # own, which used to raise KeyError here rather than reach Meta at all.
        _carousel_link = link_url or f"https://www.facebook.com/{page_id}"
        child_attachments = []
        for idx, card in enumerate(carousel_cards, start=1):
            card_link = card.get("link") or _carousel_link
            attachment: dict = {
                "link": card_link,
                "call_to_action": {
                    "type": card.get("call_to_action_type", call_to_action_type),
                    "value": {"link": card_link},
                },
            }
            if card.get("name"):
                attachment["name"] = card["name"]
            if card.get("description"):
                attachment["description"] = card["description"]
            if card.get("image_hash"):
                attachment["image_hash"] = card["image_hash"]
            if card.get("image_url"):
                attachment["picture"] = card["image_url"]
            # A child attachment takes a video_id, never a URL — same rule as the
            # single-video creative above, so a card's video_url is uploaded here
            # rather than being sent to Meta as something it cannot read. The card
            # keeps its picture, which Meta uses as the video's thumbnail.
            card_video_id = card.get("video_id")
            if not card_video_id and card.get("video_url"):
                uploaded = await upload_ad_video_from_url(
                    token, account_id, card["video_url"],
                    name=f"{name} — card {idx}",
                )
                if isinstance(uploaded, dict) and uploaded.get("error"):
                    return uploaded
                card_video_id = (uploaded or {}).get("video_id") or (uploaded or {}).get("id")
                if not card_video_id:
                    return _make_error(
                        f"Card {idx}: could not upload video from URL: {uploaded}",
                        "VIDEO_UPLOAD_FAILED", "api",
                    )
                logger.info("create_ad_creative card %d uploaded video_url → %s",
                            idx, card_video_id)
            if card_video_id:
                attachment["video_id"] = str(card_video_id)
            child_attachments.append(attachment)

        link_data = {
            "link": _carousel_link,
            "message": message,
            "child_attachments": child_attachments,
        }
        # Meta: "A 2-5 element array of link objects required for carousel ads.
        # If multi_share_optimized is set to true, this array could have up to 10
        # objects." So six or more cards is a REJECT without this flag — which is
        # also how Ads Manager offers ten. Set only past five, so a 2–5 card
        # carousel keeps the card order the user typed.
        if len(child_attachments) > 5:
            link_data["multi_share_optimized"] = True
        if lead_gen_form_id:
            # Instant-form carousel lead ad: attach the form on the carousel's
            # link_data call_to_action (verified live — Meta reads it here, same
            # as the single_image path). Without it Meta rejects the ad with
            # "Choose or create an instant form for your leads campaign."
            link_data["call_to_action"] = _with_deep_link({
                "type": call_to_action_type,
                "value": {"link": _carousel_link,
                          "lead_gen_form_id": str(lead_gen_form_id)},
            })
        object_story_spec: dict = {"page_id": page_id, "link_data": link_data}
        if instagram_actor_id:
            # v22.0 field name (legacy instagram_actor_id was retired ~Jan 2026).
            object_story_spec["instagram_user_id"] = instagram_actor_id
        logger.info("create_ad_creative[carousel] name=%s object_story_spec=%s",
                    name, json.dumps(object_story_spec))
        data: dict = {
            "name": name,
            "object_story_spec": json.dumps(object_story_spec),
        }
        if _cma:
            data["contextual_multi_ads"] = _cma
        if _music_feed is not None:
            data["asset_feed_spec"] = _music_feed
        if _gas is not None:
            data["generative_asset_spec"] = _gas
        if _dof is not None:
            data["degrees_of_freedom_spec"] = _dof
        if _tus:
            data["template_url_spec"] = _tus
        if _alt:
            data["applink_treatment"] = _alt
        return await _post(f"{account_id}/adcreatives", token, data, base=_GRAPH_BASE_V22)

    copy = copy_config or {}
    headline = copy.get("headline")
    headlines = copy.get("headlines")
    description = copy.get("description")
    descriptions = copy.get("descriptions")

    # Per-placement videos build an asset feed, not a plain video_data.
    if video_id and not placement_rules:
        _video_cta: dict = _with_deep_link({"type": call_to_action_type})
        if link_url:
            _video_cta["value"] = {"link": link_url}
        if lead_gen_form_id:
            _video_cta.setdefault("value", {})["lead_gen_form_id"] = str(lead_gen_form_id)
        video_data: dict = {
            "video_id": video_id,
            "message": message,
            "call_to_action": _video_cta,
        }
        if headline:
            video_data["title"] = headline
        if description:
            # video_data takes link_description; `description` is link_data's name
            # for it and Meta rejects it outright on a video creative.
            video_data["link_description"] = description
        if video_thumbnail_url and video_thumbnail_url != _SKIP:
            video_data["image_url"] = video_thumbnail_url
            logger.info("create_ad_creative thumbnail: caller url video_id=%s url=%s",
                        video_id, video_thumbnail_url)
        elif image_hash:
            video_data["image_hash"] = image_hash
            logger.info("create_ad_creative thumbnail: caller hash video_id=%s hash=%s",
                        video_id, image_hash)
        else:
            # Nothing usable came in. Say so with what WAS received: a caller that
            # meant to send a cover and lost it upstream looks identical here to
            # one that never had a cover, and the difference is a bug.
            logger.info(
                "create_ad_creative thumbnail: none supplied for video_id=%s "
                "(video_thumbnail_url=%r, image_hash=%r) — auto-resolving a frame",
                video_id, video_thumbnail_url, image_hash,
            )
            # Meta requires a cover and never uses a frame implicitly, so upload
            # one. No image_url fallback on purpose: handing back Meta's own CDN
            # uri is what returns "(#100) image_url should represent a valid URL".
            resolved = await resolve_video_thumbnail_hash(token, account_id, str(video_id))
            if isinstance(resolved, dict) and resolved.get("image_hash"):
                video_data["image_hash"] = resolved["image_hash"]
                logger.info(
                    "create_ad_creative auto thumbnail video_id=%s hash=%s",
                    video_id, resolved["image_hash"],
                )
            else:
                logger.warning(
                    "create_ad_creative thumbnail: auto-resolve failed for "
                    "video_id=%s — %s", video_id, resolved,
                )
                return resolved if isinstance(resolved, dict) else _make_error(
                    "Video creatives need a thumbnail (image_hash or image_url). "
                    "Provide video_thumbnail_url, or wait for Meta to finish "
                    "processing the video.",
                    "VIDEO_THUMBNAIL_REQUIRED",
                    "validation",
                )
        object_story_spec: dict = {"page_id": page_id, "video_data": video_data}
        if instagram_actor_id:
            # v22.0 field name (legacy instagram_actor_id was retired ~Jan 2026).
            object_story_spec["instagram_user_id"] = instagram_actor_id
        logger.info("create_ad_creative[video] name=%s object_story_spec=%s",
                    name, json.dumps(object_story_spec))
        return await _post(f"{account_id}/adcreatives", token, {
            "name": name,
            "object_story_spec": json.dumps(object_story_spec),
            **({"contextual_multi_ads": _cma} if _cma else {}),
            **({"asset_feed_spec": _music_feed} if _music_feed is not None else {}),
            **({"generative_asset_spec": _gas} if _gas is not None else {}),
            **({"degrees_of_freedom_spec": _dof} if _dof is not None else {}),
            **({"template_url_spec": _tus} if _tus else {}),
            **({"applink_treatment": _alt} if _alt else {}),
        }, base=_GRAPH_BASE_V22)

    _messaging_ctas = {"MESSAGE_PAGE", "WHATSAPP_MESSAGE", "INSTAGRAM_MESSAGE"}
    _cta: dict = {"type": call_to_action_type}
    if lead_gen_form_id:
        # Instant Form attach — CTA value carries lead_gen_form_id (schema CR-02).
        _cta["value"] = {"lead_gen_form_id": str(lead_gen_form_id)}
    elif call_to_action_type == "CALL_NOW" and call_phone_number:
        # Click-to-call ad: the CTA value carries the phone number as a tel: URI.
        # Meta still requires link_data.link to be a real http(s) URL, so we fall
        # back to the Page URL when the caller has no website destination (the
        # same trick the messaging CTAs use below). Live-verified shape.
        _cta["value"] = {"link": _normalize_tel(call_phone_number)}
    elif link_url and call_to_action_type not in _messaging_ctas:
        _cta["value"] = {"link": link_url}
    # link_data.link resolution:
    #  • An explicit external landing URL from the caller wins whenever the CTA is
    #    not a pure Page-chat CTA. LEAD_FROM_IG_DIRECT is the reason INSTAGRAM_
    #    MESSAGE is NOT treated as Page-only: it is a click-to-IG-Direct LEAD ad
    #    that Meta REJECTS with "Lead Generation Ads should always link to external
    #    content" unless link_data.link is a real external URL. Plain INSTAGRAM_
    #    DIRECT conversation ads never collect a link_url (the form layer marks
    #    them messaging), so they still fall through to the Page below — the
    #    presence of link_url is the safe discriminator between the two.
    #  • MESSAGE_PAGE (Messenger) and WHATSAPP_MESSAGE are genuine chat CTAs with
    #    no external landing, so they always point at the Page.
    _page_link_ctas = {"MESSAGE_PAGE", "WHATSAPP_MESSAGE"}
    _link = (
        link_url
        if link_url and call_to_action_type not in _page_link_ctas
        else f"https://www.facebook.com/{page_id}"
    )
    if lead_gen_form_id:
        # Instant-form lead ad: the form is attached to the creative via the CTA,
        # so an image/carousel creative can still collect leads (no separate
        # "lead_form" format). Meta reads link_data.call_to_action.value.lead_gen_form_id.
        _cta.setdefault("value", {})["lead_gen_form_id"] = str(lead_gen_form_id)
        if not link_url:
            # No landing page given, and for an instant form none is meant to be:
            # the form IS the destination, which is why Ads Manager never asks for
            # a URL on one of these ad sets. Meta still demands the key, and both
            # other options were rejected live on act_1231674460719224
            # (2026-09-21):
            #   the Page-URL fallback above → "Lead Generation ads should always
            #       link to external content … but this ad does not (e.g. it links
            #       to a Facebook Page)"
            #   omitting `link` entirely    → "Required field is missing; The link
            #       field is required"
            # So it must be present and must not be the Page. This is the literal
            # Ads Manager itself writes (live creative 1597978528531039), and it
            # is never followed — the click opens the form.
            #
            # Narrow by both conditions on purpose: a caller-supplied link_url
            # still wins, and MESSAGE_PAGE / WHATSAPP_MESSAGE carry no
            # lead_gen_form_id, so their Page-URL behaviour is untouched.
            _link = "http://fb.me/"
    # After the value branches above, which would otherwise overwrite the deep link.
    link_data: dict = {"link": _link, "message": message,
                       "call_to_action": _with_deep_link(_cta)}
    if _store:
        link_data["app_link_spec"] = _store
    if image_hash:
        link_data["image_hash"] = image_hash
    if image_url:
        link_data["picture"] = image_url
    if headline:
        link_data["name"] = headline
    if description:
        link_data["description"] = description
    # Ads Manager's "Display link": the domain shown under the headline. Meta
    # derives it from `link` when absent, so send it ONLY when asked — an empty
    # string would blank the line rather than restore the default.
    if link_caption:
        link_data["caption"] = link_caption

    object_story_spec = {"page_id": page_id, "link_data": link_data}
    if instagram_actor_id:
        # v22.0 field name (legacy instagram_actor_id was retired ~Jan 2026).
        object_story_spec["instagram_user_id"] = instagram_actor_id

    logger.info("create_ad_creative[single_image] name=%s object_story_spec=%s",
                name, json.dumps(object_story_spec))
    # DCO / asset_feed path — when multi-copy lists are present, prefer a full
    # asset_feed_spec (images + titles + bodies + links + CTAs) over a thin
    # titles/bodies bolt-on on a single-image link_data creative.
    # Placement assets are an asset feed too — same branch, same one ad_format.
    is_dco = bool(headlines or descriptions or call_to_action_types or placement_rules)
    if is_dco:
        asset_feed: dict = {}
        if headlines:
            asset_feed["titles"] = [{"text": h} for h in headlines[:5]]
        elif headline:
            # The ordinary single headline. Only link_data read it, so a
            # per-placement ad — which never builds link_data — published with
            # no headline at all and no error (live 2026-09-29). `headlines` is
            # the Dynamic Creative field and is blank unless that is switched on.
            asset_feed["titles"] = [{"text": headline}]
        if descriptions:
            asset_feed["bodies"] = [{"text": d} for d in descriptions[:5]]
        elif description:
            # Same gap for the description. Its own key, not `bodies`: that one
            # is the primary text, filled from `message` further down.
            asset_feed["descriptions"] = [{"text": description}]
        # Labelled per-placement images win: they ARE the images, and each one
        # is bound to its placements by a rule below.
        if placement_rules:
            # No pre-emptive rejection when the identity could not be resolved:
            # Meta owns that verdict and its wording, and guessing it here would
            # put our sentence in the sheet instead of theirs.
            if needs_instagram and not instagram_actor_id:
                logger.warning(
                    "create_ad_creative: placements target instagram but no IG "
                    "identity resolved for page %s — letting Meta answer", page_id)
            _pl_videos = list(placement_assets.get("videos") or [])
            if _pl_videos:
                asset_feed["videos"] = _pl_videos
            else:
                asset_feed["images"] = list(placement_assets.get("images") or [])
            asset_feed["asset_customization_rules"] = placement_rules
        elif image_hash:
            asset_feed["images"] = [{"hash": image_hash}]
        elif image_url:
            asset_feed["images"] = [{"url": image_url}]
        if link_url:
            asset_feed["link_urls"] = [{"website_url": link_url}]
        elif lead_gen_form_id:
            # An asset feed demands a link even when the instant form IS the
            # destination ("Asset customisation ads require a link", live
            # 2026-09-29). `_link` already holds the http://fb.me/ placeholder
            # the link_data branch uses. Gated on the form id because without
            # one `_link` is the Page url, which does not belong here.
            asset_feed["link_urls"] = [{"website_url": _link}]
        ctas = list(call_to_action_types or [])
        if not ctas and call_to_action_type:
            ctas = [call_to_action_type]
        if ctas:
            asset_feed["call_to_action_types"] = ctas[:5]
        if lead_gen_form_id and placement_rules and ctas:
            # call_to_action_types is a bare list of names with nowhere to carry
            # the form, so a per-placement leads ad fails "Missing lead form"
            # (live 2026-09-29). call_to_actions is the object form that has a
            # value slot; both keys are sent because the phone-number twin of
            # this needed the pair — call_to_actions alone gave "Missing Call To
            # Action Type" (matrix call_now_conflict, 2026-08-16).
            #
            # Narrowed to placement_rules on purpose: a multi-headline lead ad
            # has the same hole, but there is no repro for it and that same
            # experiment saw Meta silently DROP the value, so the untested path
            # is left alone rather than changed on a guess.
            asset_feed["call_to_actions"] = [
                {"type": t, "value": {"lead_gen_form_id": str(lead_gen_form_id)}}
                for t in ctas[:5]
            ]
        # Meta REQUIRES exactly one ad_formats entry on an asset feed: without
        # it the creative is rejected with "An asset feed can have exactly one
        # ad format", which failed every Dynamic-creative row (live 2026-09-02;
        # the same feed with ad_formats=["SINGLE_IMAGE"] was accepted).
        # Must match the assets in the feed: Meta rejects videos declared
        # SINGLE_IMAGE. The caller may state it; otherwise follow the assets.
        asset_feed["ad_formats"] = (
            list((placement_assets or {}).get("ad_formats") or [])
            or (["SINGLE_VIDEO"] if asset_feed.get("videos") else ["SINGLE_IMAGE"]))
        if _audios is not None:
            asset_feed["audios"] = _audios
        # Page-only object_story_spec for DCO; assets live in asset_feed_spec.
        dco_story: dict = {"page_id": page_id}
        if instagram_actor_id:
            dco_story["instagram_user_id"] = instagram_actor_id
        data = {
            "name": name,
            "object_story_spec": json.dumps(dco_story),
            "asset_feed_spec": json.dumps(asset_feed),
        }
        if message:
            # Primary text also as body if bodies weren't supplied.
            if "bodies" not in asset_feed and message:
                asset_feed["bodies"] = [{"text": message}]
                data["asset_feed_spec"] = json.dumps(asset_feed)
        if dynamic_creative_spec:
            data["dynamic_creative_spec"] = json.dumps(dynamic_creative_spec)
        if _cma:
            data["contextual_multi_ads"] = _cma
        if _gas is not None:
            data["generative_asset_spec"] = _gas
        if _dof is not None:
            data["degrees_of_freedom_spec"] = _dof
        if _tus:
            data["template_url_spec"] = _tus
        if _alt:
            data["applink_treatment"] = _alt
        return await _post(f"{account_id}/adcreatives", token, data, base=_GRAPH_BASE_V22)

    data = {
        "name": name,
        "object_story_spec": json.dumps(object_story_spec),
    }
    if dynamic_creative_spec:
        data["dynamic_creative_spec"] = json.dumps(dynamic_creative_spec)
    if _cma:
        data["contextual_multi_ads"] = _cma
    if _music_feed is not None:
        data["asset_feed_spec"] = _music_feed
    if _gas is not None:
        data["generative_asset_spec"] = _gas
    if _dof is not None:
        data["degrees_of_freedom_spec"] = _dof
    if _tus:
        data["template_url_spec"] = _tus
    if _alt:
        data["applink_treatment"] = _alt

    return await _post(f"{account_id}/adcreatives", token, data, base=_GRAPH_BASE_V22)


async def update_ad_creative(
    token: str,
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
    if headline and headlines:
        return _make_error("Cannot use both headline and headlines simultaneously.", "CONFLICTING_PARAMS", "validation")
    if description and descriptions:
        return _make_error("Cannot use both description and descriptions simultaneously.", "CONFLICTING_PARAMS", "validation")

    data: dict = {}
    if name:
        data["name"] = name
    if message:
        data["message"] = message
    if headline:
        data["title"] = headline
    if call_to_action_type:
        data["call_to_action_type"] = call_to_action_type

    asset_feed: dict = {}
    if headlines:
        asset_feed["titles"] = [{"text": h} for h in headlines]
    if descriptions:
        asset_feed["bodies"] = [{"text": d} for d in descriptions]
    if asset_feed:
        data["asset_feed_spec"] = json.dumps(asset_feed)
    if dynamic_creative_spec:
        data["dynamic_creative_spec"] = json.dumps(dynamic_creative_spec)

    if not data:
        return _make_error(NO_UPDATE_FIELDS, "NO_UPDATE_FIELDS", "validation")
    return await _post(creative_id, token, data)


# ---------------------------------------------------------------------------
# Images
# ---------------------------------------------------------------------------

async def upload_ad_image_bytes(
    token: str,
    account_id: str,
    image_bytes: bytes,
    filename: str,
    mime: str = "image/jpeg",
) -> dict:
    """Upload image bytes to act_…/adimages. Returns {image_hash, …} on success."""
    if not image_bytes:
        return _make_error("image bytes are empty", "INVALID_IMAGE", "validation")
    name = filename or "upload.jpg"
    mime = (mime or "image/jpeg").split(";")[0].strip() or "image/jpeg"
    logger.info(
        "upload_ad_image_bytes account=%s file=%s mime=%s bytes=%d",
        account_id, name, mime, len(image_bytes),
    )
    try:
        async with httpx.AsyncClient(timeout=120) as client:
            resp = await client.post(
                f"{GRAPH_BASE}/{account_id}/adimages",
                data={"access_token": token},
                files={"filename": (name, image_bytes, mime)},
            )
    except httpx.TimeoutException:
        return _make_error("Timed out uploading image to Meta", "TIMEOUT", "internal")
    except httpx.RequestError as exc:
        return _make_error(f"Network error uploading image: {exc}", "NETWORK_ERROR", "internal")
    try:
        data = resp.json()
    except Exception:
        return _make_error(resp.text[:500], str(resp.status_code), "api")
    if isinstance(data, dict) and data.get("error"):
        return data
    images = (data or {}).get("images") or {}
    if images:
        first = next(iter(images.values()))
        return {
            "type": "image",
            "image_hash": first.get("hash"),
            "image_url": first.get("url"),
            "width": first.get("width"),
            "height": first.get("height"),
            "images": images,
        }
    return data if isinstance(data, dict) else {"error": str(data)}


async def upload_ad_image(
    token: str,
    account_id: str,
    image_path: str,
    name: str | None = None,
) -> dict:
    safe_path = os.path.realpath(image_path)
    if not safe_path.startswith(ALLOWED_IMAGE_DIR + os.sep):
        logger.warning("upload_ad_image rejected path outside allowed dir: %s", image_path)
        return _make_error("Image path is outside the allowed directory", "PATH_TRAVERSAL", "validation")
    if not os.path.isfile(safe_path):
        return _make_error(f"Image file not found: {image_path}", "FILE_NOT_FOUND", "validation")
    filename = name or os.path.basename(safe_path)
    mime = "image/png" if safe_path.lower().endswith(".png") else "image/jpeg"
    with open(safe_path, "rb") as f:
        image_bytes = f.read()
    return await upload_ad_image_bytes(token, account_id, image_bytes, filename, mime)


async def get_ad_image(token: str, ad_id: str) -> dict:
    """Download the creative image for an ad and return URL + base64 preview."""
    creatives = await get_ad_creatives(token, ad_id)
    if "error" in creatives:
        return creatives
    items = creatives.get("data", [])
    if not items:
        return _make_error("No creatives found for this ad", "NOT_FOUND", "api")
    creative = items[0]
    image_url = creative.get("image_url") or creative.get("thumbnail_url")
    result = {
        "ad_id": ad_id,
        "creative_id": creative.get("id"),
        "image_url": image_url,
        "thumbnail_url": creative.get("thumbnail_url"),
        "creative_details": creative,
    }
    if image_url:
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                img_resp = await client.get(image_url)
            result["image_base64"] = base64.b64encode(img_resp.content).decode()
            result["image_content_type"] = img_resp.headers.get("content-type", "image/jpeg")
        except Exception as exc:
            logger.warning("get_ad_image failed to fetch image for ad %s: %s", ad_id, exc)
            result["image_download_error"] = str(exc)
    return result


# ---------------------------------------------------------------------------
# Insights helpers
# ---------------------------------------------------------------------------

# Common action types surfaced as top-level convenience fields
_SURFACE_ACTIONS: dict[str, list[str]] = {
    "purchases": ["purchase", "omni_purchase"],
    "leads": ["lead", "onsite_conversion.lead_grouped", "leadgen_grouped"],
    "link_clicks": ["link_click"],
    "landing_page_views": ["landing_page_view"],
    "page_likes": ["like"],
    "video_views": ["video_view"],
    "post_engagements": ["post_engagement"],
    "conversions": [
        "purchase", "omni_purchase", "lead", "onsite_conversion.lead_grouped",
        "leadgen_grouped", "offsite_conversion.fb_pixel_purchase",
        "offsite_conversion.fb_pixel_lead", "omni_complete_registration",
        "complete_registration"
    ],
    "adds_to_cart": ["add_to_cart", "omni_add_to_cart"],
    "checkouts_initiated": ["initiate_checkout", "omni_initiated_checkout"],
    "registrations_completed": ["complete_registration", "omni_complete_registration"],
}


_INSIGHTS_INT_FIELDS = frozenset({"impressions", "clicks", "reach", "inline_link_clicks"})
_INSIGHTS_FLOAT_FIELDS = frozenset({"spend", "ctr", "cpc", "cpm", "frequency", "unique_clicks", "unique_ctr"})


def _enrich_insights_data(rows: list) -> list:
    """Flatten actions[] to a dict and surface common conversions as top-level fields.

    Adds:
    - actions_dict: {action_type: float} for easy programmatic lookup
    - purchases / leads / link_clicks / etc. as top-level floats when present in actions
    - purchase_roas: explicitly null when absent (silent omission was misleading)
    """
    for row in rows:
        for f in _INSIGHTS_INT_FIELDS:
            if f in row:
                try:
                    row[f] = int(row[f])
                except (ValueError, TypeError):
                    pass
        for f in _INSIGHTS_FLOAT_FIELDS:
            if f in row:
                try:
                    row[f] = float(row[f])
                except (ValueError, TypeError):
                    pass
        actions: dict[str, float] = {
            a["action_type"]: float(a.get("value", 0))
            for a in row.get("actions", [])
        }
        row["actions_dict"] = actions
        for label, keys in _SURFACE_ACTIONS.items():
            val = next((actions[k] for k in keys if k in actions), None)
            if val is not None:
                row[label] = val
        if "purchase_roas" not in row:
            row["purchase_roas"] = None

        # Video play actions — flatten from video_play_actions array
        video_plays_list = row.pop("video_play_actions", None) or []
        video_plays = sum(float(v.get("value", 0)) for v in video_plays_list if v.get("action_type") == "video_view")
        if video_plays_list:
            row["video_play_actions"] = int(video_plays)

        # Thru plays — flatten from video_thruplay_watched_actions array
        thruplay_list = row.pop("video_thruplay_watched_actions", None) or []
        thru_plays = sum(float(v.get("value", 0)) for v in thruplay_list if v.get("action_type") == "video_view")
        if thruplay_list:
            row["video_thruplay_watched_actions"] = int(thru_plays)

        # "+ Metric" array fields (only present when requested): one number each.
        for field in INSIGHTS_EXTRA_ARRAY_FIELDS:
            raw = row.get(field)
            if isinstance(raw, list):
                total = 0.0
                for item in raw:
                    try:
                        total += float((item or {}).get("value") or 0)
                    except (TypeError, ValueError, AttributeError):
                        continue
                row[field] = round(total, 4)

    return rows


# ---------------------------------------------------------------------------
# Insights field builder
# ---------------------------------------------------------------------------

def build_insights_fields(requested: list[str] | None) -> str:
    """Build Meta API fields string from a list of requested field names.

    Always includes identity fields (campaign_name, adset_name, ad_name).
    Automatically adds `actions` when any action-derived field is requested.
    Automatically adds `action_values` when purchase_roas is requested.
    Falls back to INSIGHTS_FIELDS if requested is None or empty.

    Raises ValueError naming any field that isn't a recognized metric — a
    silently-ignored unknown field used to make the call "succeed" with only
    identity columns and zero actual metrics, which read as real (empty) data
    instead of the caller's mistake it actually was.
    """
    if not requested:
        return INSIGHTS_FIELDS

    fields: set[str] = set(INSIGHTS_IDENTITY_FIELDS)
    needs_actions = False
    needs_action_values = False
    unknown: list[str] = []

    _ALIAS_MAP = {
        "roas": "purchase_roas",
        "conversions": "purchases",
        "cost": "spend",
        "avg_cpc": "cpc",
        "ctr_pct": "ctr",
        "avg_cpm": "cpm",
    }

    for f in requested:
        f = f.strip()
        f = _ALIAS_MAP.get(f.lower(), f)
        if f in INSIGHTS_DIRECT_FIELDS:
            fields.add(f)
        elif f in INSIGHTS_ACTION_DERIVED_FIELDS:
            needs_actions = True  # derived at enrichment time from actions[]
        elif f in INSIGHTS_ACTION_VALUE_FIELDS:
            fields.add(f)
            needs_action_values = True
        elif f in INSIGHTS_RAW_FIELDS:
            fields.add(f)
        else:
            unknown.append(f)

    if unknown:
        valid = sorted(INSIGHTS_DIRECT_FIELDS | INSIGHTS_ACTION_DERIVED_FIELDS
                       | INSIGHTS_ACTION_VALUE_FIELDS | INSIGHTS_RAW_FIELDS)
        raise ValueError(
            f"Invalid insights field(s) {unknown} — not a recognized Meta metric. "
            f"Valid fields: {', '.join(valid)}"
        )

    if needs_actions:
        fields.add("actions")
    if needs_action_values:
        fields.add("action_values")

    return ",".join(sorted(fields))


# ---------------------------------------------------------------------------
# Insights
# ---------------------------------------------------------------------------

def _child_filtering(adset_ids: list[str] | None, ad_ids: list[str] | None,
                     campaign_ids: list[str] | None = None) -> str | None:
    """Build Meta's `filtering` JSON to scope an insights call to specific
    campaigns/adsets/ads. e.g. an ACCOUNT-level call with campaign_ids=[A,B] and
    level="account" returns ONE row aggregating only those campaigns; a campaign
    call with adset_ids=[X,Y] returns only those adsets. Returns None when no ids
    are given, so existing calls are unaffected."""
    flt: list[dict] = []
    if campaign_ids:
        flt.append({"field": "campaign.id", "operator": "IN", "value": list(campaign_ids)})
    if adset_ids:
        flt.append({"field": "adset.id", "operator": "IN", "value": list(adset_ids)})
    if ad_ids:
        flt.append({"field": "ad.id", "operator": "IN", "value": list(ad_ids)})
    return json.dumps(flt) if flt else None


_ROLLING_DAYS = {
    "last_3d": 3, "last_7d": 7, "last_14d": 14,
    "last_28d": 28, "last_30d": 30, "last_90d": 90,
    "last_3_days": 3, "last_7_days": 7, "last_14_days": 14,
    "last_28_days": 28, "last_30_days": 30, "last_90_days": 90,
}


async def get_insights(
    token: str,
    object_id: str,
    since: str | None = None,
    until: str | None = None,
    time_range: str | None = None,  # optional preset fallback
    breakdown: str | None = None,
    level: str = "campaign",
    action_attribution_windows: list | None = None,
    time_increment: int | str | None = None,
    requested_fields: list[str] | None = None,
    adset_ids: list[str] | None = None,
    ad_ids: list[str] | None = None,
    campaign_ids: list[str] | None = None,
    action_breakdowns: str | None = None,
) -> dict:
    for err in (_check_breakdowns(breakdown, META_BREAKDOWNS, "breakdown"),
                _check_breakdowns(action_breakdowns, META_ACTION_BREAKDOWNS,
                                  "action_breakdowns")):
        if err:
            return err
    try:
        fields = build_insights_fields(requested_fields)
    except ValueError as e:
        return {"error": str(e)}
    params: dict = {
        "fields": fields,
        "level": level,
    }
    # Scope to specific campaigns/adsets/ads (e.g. account-level call with
    # campaign_ids + level="account" → ONE row aggregating just those campaigns).
    child_filter = _child_filtering(adset_ids, ad_ids, campaign_ids)
    if child_filter:
        params["filtering"] = child_filter

    # Meta's default page size is 25 — the SAME truncation the two branches
    # below already guard against (time_increment/breakdown), but it was never
    # set for a plain entity-level call (no breakdown, no time_increment),
    # which is exactly what the comparison tool below uses. An account with
    # more than 25 campaigns/ad sets delivering in a period silently lost
    # everything past the 25th, with no error and no truncation signal.
    params.setdefault("limit", 500)

    logger.debug("get_insights level=%s object_id=%s fields=%s", level, object_id, params["fields"])

    # Custom date range (priority)
    if since and until:
        params["time_range"] = json.dumps({
            "since": since,
            "until": until
        })
    # Fallback to preset (optional): rolling windows exclude today and end on yesterday (Kunal rule)
    elif time_range:
        tr_low = str(time_range).lower().strip()
        if tr_low in _ROLLING_DAYS:
            n = _ROLLING_DAYS[tr_low]
            cur_until = date.today() - timedelta(days=1)
            cur_since = cur_until - timedelta(days=n - 1)
            params["time_range"] = json.dumps({
                "since": cur_since.isoformat(),
                "until": cur_until.isoformat()
            })
        else:
            params["date_preset"] = time_range

    if time_increment is not None:
        params["time_increment"] = time_increment
        # Time-series queries return one row per entity PER DAY. Account-level
        # daily breakdowns over a month easily exceed Meta's default page size
        # of 25 — without a higher limit the response is truncated to the first
        # 25 rows and a given campaign's daily rows can fall off the page
        # entirely (→ empty line charts). Raise it so all rows come back.
        params.setdefault("limit", 500)

    if breakdown:
        params["breakdowns"] = breakdown
        # Default limit is 25 — raise it so breakdown queries (e.g. region) return all rows
        params.setdefault("limit", 500)
        # Placement breakdowns conflict with action_type-based fields.
        # Strip them to avoid Meta API error: "combination of breakdown columns is invalid".
        _PLACEMENT_BREAKDOWNS = {"publisher_platform", "platform_position", "device_platform", "impression_device"}
        if {b.strip() for b in breakdown.split(",")} & _PLACEMENT_BREAKDOWNS:
            params["fields"] = ",".join(
                f for f in params["fields"].split(",")
                if f.strip() not in {
                    "actions", "action_values", "cost_per_action_type",
                    "video_play_actions", "video_thruplay_watched_actions",
                }
            )

    # action_breakdowns split the ACTIONS array within each row (by device /
    # destination / reaction / …) — distinct from `breakdowns`, which split the rows.
    # Pass-through so any Graph-API action breakdown works; only set when requested so
    # existing calls are byte-for-byte unchanged.
    if action_breakdowns:
        params["action_breakdowns"] = action_breakdowns

    if action_attribution_windows:
        params["action_attribution_windows"] = json.dumps(action_attribution_windows)

    result = await _get_insights_all_pages(f"{object_id}/insights", token, params)
    if isinstance(result.get("data"), list):
        result["data"] = _enrich_insights_data(result["data"])
    return result


# Page sizes tried in order when Meta answers "Please reduce the amount of data
# you're asking for" on the FIRST page of an insights read.
_INSIGHTS_PAGE_SIZES = (500, 100, 25)
# Backstop against a cursor that never ends (not a cap on normal reads: 400
# pages × 500 rows = 200k rows).
_INSIGHTS_MAX_PAGES = 400


def _is_too_much_data_error(res: dict) -> bool:
    err = res.get("error") if isinstance(res, dict) else None
    blob = json.dumps(err).lower() if err is not None else ""
    return "reduce the amount of data" in blob or "too much data" in blob


async def _get_insights_all_pages(path: str, token: str, params: dict) -> dict:
    """Read EVERY page of an insights edge.

    A single `_get` returns only the first page (25 rows by default, 500 with
    a raised limit). Account reads at level=campaign/adset/ad, daily series and
    breakdowns routinely exceed that, and the missing pages were silently
    dropped: a 100+ campaign list came back incomplete and per-day totals for
    the SAME dates differed between a 30-day and a 7-day read depending on
    which rows fell off the first page (86d461v45). Follows
    `paging.cursors.after` to the end; a failure on a later page keeps the rows
    already read and flags the result as partial instead of discarding it.
    """
    base = dict(params or {})
    requested_limit = base.pop("limit", None)
    sizes = [int(requested_limit)] if requested_limit else []
    sizes += [s for s in _INSIGHTS_PAGE_SIZES if s not in sizes]

    first: dict | None = None
    for size in sizes:
        first = await _get(path, token, {**base, "limit": size})
        if not _is_too_much_data_error(first):
            break
        logger.warning("insights GET /%s: too much data at limit=%s, retrying smaller", path, size)
    else:
        size = sizes[-1]
    if not isinstance(first, dict) or first.get("error"):
        return first if isinstance(first, dict) else {"data": first or []}

    rows: list = list(first.get("data") or [])
    paging = first.get("paging") or {}
    seen: set[str] = set()
    pages = 1
    partial_reason = ""
    while True:
        after = ((paging.get("cursors") or {}).get("after"))
        if not after or not paging.get("next"):
            break
        if after in seen:
            logger.warning("insights GET /%s repeated cursor, stopping at %d row(s)", path, len(rows))
            break
        if pages >= _INSIGHTS_MAX_PAGES:
            partial_reason = f"stopped after {pages} pages ({len(rows)} rows)"
            break
        seen.add(after)
        res = await _get(path, token, {**base, "limit": size, "after": after})
        if not isinstance(res, dict) or res.get("error"):
            partial_reason = str((res or {}).get("error") if isinstance(res, dict) else res)[:300]
            logger.warning("insights GET /%s failed on page %d, keeping %d row(s): %s",
                           path, pages + 1, len(rows), partial_reason)
            break
        rows.extend(res.get("data") or [])
        paging = res.get("paging") or {}
        pages += 1

    out = {k: v for k, v in first.items() if k not in ("data", "paging")}
    out["data"] = rows
    if partial_reason:
        out["partial"] = True
        out["warning"] = f"Only part of the insights could be read: {partial_reason}"
    if pages > 1:
        logger.info("insights GET /%s collected %d row(s) over %d page(s)", path, len(rows), pages)
    return out


async def get_account_insights(token: str, account_id: str, date_preset: str) -> dict:
    return await get_insights(token, account_id, time_range=date_preset, level="account")


async def get_campaign_insights(token: str, campaign_id: str, date_preset: str,
                                adset_ids: list[str] | None = None,
                                ad_ids: list[str] | None = None) -> dict:
    return await get_insights(token, campaign_id, time_range=date_preset, level="campaign",
                              adset_ids=adset_ids, ad_ids=ad_ids)


async def get_insights_comparison(
    token: str,
    object_id: str,
    period1_preset: str,
    period2_preset: str | None = None,
    level: str = "campaign",
    breakdown: str | None = None,
    requested_fields: list[str] | None = None,
    adset_ids: list[str] | None = None,
    ad_ids: list[str] | None = None,
    campaign_ids: list[str] | None = None,
    time_increment: int | str | None = None,
    action_breakdowns: str | None = None,
    exact_periods: bool = False,
) -> dict:
    """Fetch insights for two periods and return compact delta comparison.

    time_increment (daily/weekly buckets) turns this into a TIME-SERIES comparison:
    each period is fetched as day-by-day rows and the two series are aligned by
    POSITION (day 1 vs day 1 …), not by an absolute-date key — because calendar
    dates never overlap across two different periods. Equal-length windows give a
    full per-day comparison; unequal windows degrade to the overlapping prefix.

    period1_preset / period2_preset each accept a Meta date_preset OR an explicit
    "YYYY-MM-DD to YYYY-MM-DD" range. If period2_preset is OMITTED, the baseline is
    auto-derived as the equal-length window immediately BEFORE period1 (so
    "last 14 days" → vs the prior 14 days). When period2_preset is GIVEN it is used
    exactly as-is (any length — supports YoY / arbitrary pairs like "5-10 vs 10-30").
    """
    _RANGE_RE = re.compile(r"^\s*(\d{4}-\d{2}-\d{2})\s*(?:to|\.\.|,)\s*(\d{4}-\d{2}-\d{2})\s*$")
    _ROLLING_DAYS = {"last_3d": 3, "last_7d": 7, "last_14d": 14,
                     "last_28d": 28, "last_30d": 30, "last_90d": 90}
    _CALENDAR_PRIOR = {
        "today": "yesterday",
        "this_week_mon_today": "last_week_mon_sun",
        "this_week_sun_today": "last_week_sun_sat",
        "this_month": "last_month",
        "this_quarter": "last_quarter",
        "this_year": "last_year",
    }

    def _as_range(spec):
        m = _RANGE_RE.match(spec or "")
        return (m.group(1), m.group(2)) if m else None

    def _prior_range(since_s: str, until_s: str) -> str:
        s, u = date.fromisoformat(since_s), date.fromisoformat(until_s)
        length = (u - s).days + 1
        pu = s - timedelta(days=1)
        ps = pu - timedelta(days=length - 1)
        return f"{ps} to {pu}"

    p1_spec, p2_spec = period1_preset, period2_preset

    # A rolling period1 preset is pinned to explicit dates ending yesterday so the
    # baseline below can be derived from (and checked against) the same window.
    if p1_spec in _ROLLING_DAYS:
        n = _ROLLING_DAYS[p1_spec]
        cur_until = date.today() - timedelta(days=1)
        cur_since = cur_until - timedelta(days=n - 1)
        p1_spec = f"{cur_since} to {cur_until}"

    # An explicit baseline that OVERLAPS the current window is never a valid
    # previous period (14zf25zk45k: 13→19 Oct vs 07→13 Oct shared 13 Oct). Replace
    # it with the equal-length window immediately before period1. Non-overlapping
    # explicit baselines (YoY, arbitrary pairs) are used exactly as given.
    # `exact_periods` (Governance) skips this: its pairs overlap BY DESIGN —
    # campaign-to-date contains the other period — and rewriting them swapped
    # campaign-to-date for an unrelated window (one Meta then refuses, #3018,
    # when it reaches back past 37 months).
    if p2_spec is not None and not exact_periods:
        _r1, _r2 = _as_range(p1_spec), _as_range(p2_spec)
        if _r1 and _r2 and _r2[0] <= _r1[1] and _r2[1] >= _r1[0]:
            _fixed = _prior_range(_r1[0], _r1[1])
            logger.warning(
                "get_insights_comparison: period2 %s overlaps period1 %s → using adjacent prior %s",
                p2_spec, p1_spec, _fixed,
            )
            p2_spec = _fixed

    # Auto-derive the baseline only when period2 is omitted.
    if p2_spec is None:
        rng = _as_range(p1_spec)
        if rng:
            p2_spec = _prior_range(rng[0], rng[1])
        elif p1_spec in _ROLLING_DAYS:
            n = _ROLLING_DAYS[p1_spec]
            cur_until = date.today() - timedelta(days=1)     # last_Nd excludes today
            cur_since = cur_until - timedelta(days=n - 1)
            p1_spec = f"{cur_since} to {cur_until}"           # pin to dates so both windows are adjacent
            p2_spec = _prior_range(str(cur_since), str(cur_until))
        elif p1_spec in _CALENDAR_PRIOR:
            p2_spec = _CALENDAR_PRIOR[p1_spec]
        else:
            # All-time / non-derivable period1 (e.g. "maximum"/"data_maximum") has
            # no prior period to compare against → return NO comparison data
            # (empty, success), not an error.
            logger.info(
                "get_insights_comparison: no baseline for period1=%r → returning no data (no error)",
                p1_spec,
            )
            return {
                "success": True,
                "data": {"period1": p1_spec, "period2": None, "entities": []},
            }

    def _fetch(spec):
        rng = _as_range(spec)
        if rng:
            coro = get_insights(token, object_id, since=rng[0], until=rng[1], level=level,
                                breakdown=breakdown, requested_fields=requested_fields,
                                adset_ids=adset_ids, ad_ids=ad_ids, campaign_ids=campaign_ids,
                                time_increment=time_increment, action_breakdowns=action_breakdowns)
            return coro, f"{rng[0]} to {rng[1]}"
        coro = get_insights(token, object_id, time_range=spec, level=level,
                            breakdown=breakdown, requested_fields=requested_fields,
                            adset_ids=adset_ids, ad_ids=ad_ids, campaign_ids=campaign_ids,
                            time_increment=time_increment, action_breakdowns=action_breakdowns)
        return coro, spec

    fetch1, period1_label = _fetch(p1_spec)
    fetch2, period2_label = _fetch(p2_spec)

    logger.info(
        "get_insights_comparison object_id=%s level=%s period1=%s period2=%s breakdown=%s",
        object_id, level, period1_label, period2_label, breakdown,
    )
    logger.info(
        "get_insights_comparison periods → current(period1)=%s baseline(period2)=%s",
        period1_label, period2_label,
    )

    p1_result, p2_result = await asyncio.gather(fetch1, fetch2)

    # A FAILED PERIOD IS AN ERROR, NOT AN EMPTY PERIOD. Each fetch can come back
    # as {"error": …} (an API validation error, an over-long time_range, a
    # rate limit). Merging it as if it were data produced `success: True` with
    # that period's metrics silently missing — a long campaign-to-date baseline
    # that Meta rejected read as "no data" on the dashboard. Same contract as
    # Google's get_performance_comparison: report which period failed and why.
    for _label, _res in ((period1_label, p1_result), (period2_label, p2_result)):
        _err = _res.get("error") if isinstance(_res, dict) else None
        if _err:
            _msg = _err.get("message") if isinstance(_err, dict) else str(_err)
            _code = _err.get("code") if isinstance(_err, dict) else None
            logger.warning("get_insights_comparison: period %s failed: %s", _label, _err)
            return {
                "success": False,
                "error": (
                    f"Meta insights for {_label} failed"
                    + (f" (#{_code})" if _code else "") + f": {_msg or _err}"
                ),
            }

    def _count_rows(r):
        d = r.get("data", [])
        return len(d) if isinstance(d, list) else len(d.get("data") or [])
    logger.debug(
        "get_insights_comparison period1(%s) rows=%s err=%s | period2(%s) rows=%s err=%s",
        period1_label, _count_rows(p1_result), p1_result.get("error"),
        period2_label, _count_rows(p2_result), p2_result.get("error"),
    )

    def _rows(result: dict) -> list[dict]:
        data = result.get("data", [])
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            return data.get("data") or []
        return []

    # Breakdown dimension(s) THIS request asked for (e.g. "device_platform",
    # "publisher_platform,platform_position", "age"). Keying on these — instead of
    # a hardcoded field list — means ANY Meta breakdown groups correctly. A
    # dimension the old fixed list happened to omit (device_platform,
    # impression_device, city, …) previously collapsed every cell into ONE
    # campaign-named row; reading the request breakdown makes it generic.
    _bd_fields = [f.strip() for f in str(breakdown or "").split(",") if f.strip()]

    # The id field THIS level's own rows carry — never another level's.
    _OWN_ID_FIELD = {"campaign": "campaign_id", "adset": "adset_id", "ad": "ad_id"}.get(level)

    def _entity_key(row: dict) -> str:
        """Build a unique key for matching rows across periods.

        PREFERS THE ENTITY'S OWN ID, not its name: two campaigns (or ad sets,
        or ads) in the same account can share an exact name, and keying on
        name alone silently merged them into one row, with whichever id
        happened to survive and the other entity's distinct metrics simply
        gone — no error, no warning. Breakdown dimension(s) are still
        appended so a campaign split by e.g. device_platform gets one row
        per device rather than one merged row. Falls back to name only when
        no id is present on the row at all (e.g. a 'total' style row, or a
        provider field change)."""
        own_id = row.get(_OWN_ID_FIELD) if _OWN_ID_FIELD else None
        parts = [str(own_id)] if own_id else [
            str(row[f]) for f in ("campaign_name", "adset_name", "ad_name") if row.get(f)
        ]
        for f in _bd_fields:
            v = row.get(f)
            if v:
                parts.append(str(v))
        return " | ".join(parts) if parts else "total"

    def _display_name(r1: dict, r2: dict, fallback: str) -> str:
        """The entity's human name — ALWAYS the name, never `_entity_key`'s
        id-based matching key, which would otherwise now show a raw Meta id
        in the UI wherever an id was available to key on."""
        for row in (r1, r2):
            for f in ("campaign_name", "adset_name", "ad_name"):
                v = row.get(f)
                if v:
                    return str(v)
        return fallback

    _NUMERIC_FIELDS = {
        "spend", "impressions", "clicks", "reach", "frequency",
        "ctr", "cpc", "cpm", "unique_clicks", "unique_ctr",
        "purchase_roas", "inline_link_clicks",
        "video_play_actions", "video_thruplay_watched_actions",
        "link_clicks", "landing_page_views", "purchases", "leads",
        "video_views", "post_engagements",
    } | INSIGHTS_EXTRA_FIELDS

    def _scalar(v):
        # purchase_roas arrives as Meta's list [{"action_type": ..., "value": "11.4"}];
        # float(list) failed, so ROAS change was always "not reported" (45K R4).
        if isinstance(v, list):
            vals = [x.get("value") for x in v if isinstance(x, dict) and x.get("value") is not None]
            return vals[0] if vals else None
        return v

    def _delta_pct(v1, v2) -> float | None:
        try:
            v1, v2 = float(_scalar(v1)), float(_scalar(v2))
            if v2 == 0:
                return None
            return round((v1 - v2) / v2 * 100, 2)
        except (TypeError, ValueError):
            return None

    #: Raw Meta arrays carried through the merge UNCHANGED, per period.
    #:
    #: `actions` / `action_values` are already fetched — INSIGHTS_FIELDS asks for
    #: both — but `_build_metrics` keeps only SCALAR fields, so they were being
    #: dropped here even though they were right there on the row. Consumers that
    #: need an all-action-types total (Governance's `conversions` /
    #: `conversion_value`) could not reconstruct one from the flattened
    #: purchases/leads/link_clicks scalars, because those are specific action
    #: types rather than the whole array.
    #:
    #: Deliberately a PASS-THROUGH, not a sum. Summing action types here would
    #: create a second definition of "conversions" alongside the one the alert
    #: evaluator already owns (campaign_management/controllers/metrics_alert.py
    #: ::_extract_conversions), and the two would drift. The caller derives.
    #:
    #: Additive only: nothing existing is renamed, removed or re-typed, so every
    #: current consumer of this tool (chat, Saved Reports) sees exactly what it
    #: saw before.
    _RAW_ACTION_FIELDS = ("actions", "action_values")

    def _attach_action_arrays(entity: dict, r1: dict, r2: dict) -> None:
        for field in _RAW_ACTION_FIELDS:
            for suffix, row in (("p1", r1), ("p2", r2)):
                value = row.get(field)
                if value:
                    entity[f"{field}_{suffix}"] = value

    def _build_metrics(r1: dict, r2: dict) -> dict:
        metrics: dict = {}
        for field in sorted(_NUMERIC_FIELDS & (set(r1) | set(r2))):
            v1, v2 = r1.get(field), r2.get(field)
            if v1 is None and v2 is None:
                continue
            delta = _delta_pct(v1, v2)
            metrics[field] = {
                "period1": v1,
                "period2": v2,
                "delta_pct": delta,
                "direction": ("up" if delta and delta > 0 else "down" if delta and delta < 0 else "flat"),
            }
        return metrics

    entities = []
    if time_increment:
        p1_list, p2_list = _rows(p1_result), _rows(p2_result)
        # Breakdown fields come from the REQUEST ("publisher_platform,platform_position",
        # "age", …) — never a hardcoded list — so any breakdown is supported.
        bd_fields = [f.strip() for f in str(breakdown or "").split(",") if f.strip()]

        def _day_ordinals(rows: list[dict]) -> dict:
            """Map each distinct date → its position within the period (day 1, 2 …).
            Calendar dates never overlap across two periods, so days align by ORDINAL."""
            order: dict = {}
            for r in rows:
                d = r.get("date_start") or r.get("date")
                if d is not None and d not in order:
                    order[d] = len(order)
            return order

        if bd_fields:
            # TIME SERIES × BREAKDOWN (e.g. date × placement): pair each
            # (day, breakdown-cell) against the SAME breakdown on the positionally
            # corresponding baseline day — key = (ordinal day, breakdown values).
            # Carry date_start + the breakdown fields onto the entity so the table
            # can render BOTH dimension columns (the single `name` cannot).
            def _bkey(r: dict) -> tuple:
                return tuple(str(r.get(f, "")) for f in bd_fields)
            p1_ord, p2_ord = _day_ordinals(p1_list), _day_ordinals(p2_list)
            p2_map = {
                (p2_ord.get(r.get("date_start") or r.get("date")), _bkey(r)): r
                for r in p2_list
            }
            for r1 in p1_list:
                d1 = r1.get("date_start") or r1.get("date")
                r2 = p2_map.get((p1_ord.get(d1), _bkey(r1)), {})
                ent: dict = {"name": str(d1 or ""), "metrics": _build_metrics(r1, r2)}
                _attach_action_arrays(ent, r1, r2)
                if d1 is not None:
                    ent["date_start"] = d1
                for f in bd_fields:
                    if r1.get(f) is not None:
                        ent[f] = r1.get(f)
                entities.append(ent)
        else:
            # TIME SERIES only: align day-by-day by POSITION. Iterate the FULL
            # period1 series so a shorter period2 never truncates period1's days;
            # a day with no period2 counterpart gets an empty r2 (delta = "—").
            for i in range(len(p1_list)):
                r1 = p1_list[i]
                r2 = p2_list[i] if i < len(p2_list) else {}
                name = str(r1.get("date_start") or r1.get("date") or f"day {i + 1}")
                _ts_ent = {"name": name, "metrics": _build_metrics(r1, r2)}
                _attach_action_arrays(_ts_ent, r1, r2)
                entities.append(_ts_ent)
    else:
        p1_rows = {_entity_key(r): r for r in _rows(p1_result)}
        p2_rows = {_entity_key(r): r for r in _rows(p2_result)}
        all_keys = sorted(set(p1_rows) | set(p2_rows))
        for key in all_keys:
            r1 = p1_rows.get(key, {})
            r2 = p2_rows.get(key, {})
            entity: dict = {"name": _display_name(r1, r2, key)}
            # Parent/self ids — get_insights now requests these (see
            # INSIGHTS_IDENTITY_FIELDS), but this comparison tool hand-builds its
            # own compact {name, metrics} shape rather than passing rows through,
            # so the ids would otherwise be silently dropped even though they're
            # right there on r1/r2. Prefer whichever period actually has them
            # (an entity present in only one period still gets its id).
            for _id_field in ("campaign_id", "adset_id", "ad_id"):
                _v = r1.get(_id_field) or r2.get(_id_field)
                if _v:
                    entity[_id_field] = _v
            # Carry the breakdown dimension value(s) onto the entity so a consumer
            # (e.g. the report's paired-delta table) can render the dimension column
            # — e.g. "Device Platform" = desktop/mobile_app — instead of falling back
            # to the campaign name. Mirrors the time-series×breakdown branch above.
            for _bf in _bd_fields:
                _bv = r1.get(_bf) or r2.get(_bf)
                if _bv is not None:
                    entity[_bf] = _bv
            entity["metrics"] = _build_metrics(r1, r2)
            _attach_action_arrays(entity, r1, r2)
            entities.append(entity)

    if logger.isEnabledFor(logging.DEBUG):
        _nonzero = sum(
            1
            for e in entities
            for v in (e.get("metrics") or {}).values()
            if isinstance(v.get("delta_pct"), (int, float)) and v.get("delta_pct") != 0
        )
        logger.debug(
            "get_insights_comparison result — %d entities, %d non-zero deltas",
            len(entities), _nonzero,
        )
    # A period with a `paging.next` was cut at the page limit (500 rows):
    # say so, so a caller never treats a partial account as the whole one.
    def _has_more(res: dict) -> bool:
        data = res.get("data")
        paging = res.get("paging") or (data.get("paging") if isinstance(data, dict) else None) or {}
        return bool(paging.get("next"))

    return {
        "success": True,
        "data": {
            "period1": period1_label,
            "period2": period2_label,
            "level": level,
            "breakdown": breakdown,
            "entities": entities,
            "truncated": _has_more(p1_result) or _has_more(p2_result),
        }
    }


async def bulk_get_insights(
    token: str,
    object_ids: list,
    since: str | None = None,
    until: str | None = None,
    time_range: str | None = None,
    breakdown: str | None = None,
    level: str = "campaign",
    action_attribution_windows: list | None = None,
    requested_fields: list[str] | None = None,
    adset_ids: list[str] | None = None,
    ad_ids: list[str] | None = None,
) -> dict:
    if err := _check_breakdowns(breakdown, META_BREAKDOWNS, "breakdown"):
        return err
    try:
        fields = build_insights_fields(requested_fields)
    except ValueError as e:
        return {"error": str(e)}
    child_filter = _child_filtering(adset_ids, ad_ids)

    logger.debug("bulk_get_insights level=%s object_ids=%s fields=%s", level, object_ids, fields)

    def _url(oid: str) -> str:
        # Every interpolated value is percent-encoded: this string is a raw query
        # string, not an httpx params dict, so an unencoded "&" in any value
        # (e.g. since="2026-01-01&pretty=1") would reach Meta as an extra param.
        url = (f"{quote(str(oid), safe='')}/insights?fields={quote(fields, safe=',')}"
               f"&level={quote(level, safe='')}")
        if since and until:
            url += f"&time_range={quote(json.dumps({'since': since, 'until': until}), safe='')}"
        elif time_range:
            url += f"&date_preset={quote(time_range, safe='')}"
        else:
            url += "&date_preset=last_30d"
        if breakdown:
            url += f"&breakdowns={quote(breakdown, safe=',')}"
        url += "&limit=500"
        if action_attribution_windows:
            url += ("&action_attribution_windows="
                    f"{quote(json.dumps(action_attribution_windows), safe='')}")
        if child_filter:
            url += f"&filtering={quote(child_filter, safe='')}"
        return url

    all_requests = [{"method": "GET", "relative_url": _url(oid)} for oid in object_ids]
    # Meta batch API limit is 50 sub-requests per call — chunk and merge.
    raw = []
    for i in range(0, len(all_requests), 50):
        raw.extend(await _batch(token, all_requests[i:i + 50]))
    # A batch sub-response is only the FIRST page — follow each one's
    # paging.next (concurrently; most have a single page and cost nothing).
    bodies = [json.loads(r["body"]) for r in raw]
    bodies = await asyncio.gather(*(
        _drain(b, token) if r["code"] == 200 and isinstance(b, dict) else _as_is(b)
        for r, b in zip(raw, bodies)
    ))
    results = {}
    for oid, r, parsed in zip(object_ids, raw, bodies):
        if r["code"] == 200 and isinstance(parsed.get("data"), list):
            parsed["data"] = _enrich_insights_data(parsed["data"])
        elif r["code"] != 200:
            parsed = {"error": parsed}
        results[oid] = parsed
    return results


async def bulk_get_account_insights(
    token: str,
    account_ids: list,
    since: str | None = None,
    until: str | None = None,
    date_preset: str | None = None,
    breakdown: str | None = None,
    requested_fields: list[str] | None = None,
) -> dict:
    return await bulk_get_insights(
        token, account_ids, since=since, until=until, time_range=date_preset, level="account",
        breakdown=breakdown, requested_fields=requested_fields,
    )


async def bulk_get_campaign_insights(
    token: str,
    campaign_ids: list,
    since: str | None = None,
    until: str | None = None,
    date_preset: str | None = None,
    breakdown: str | None = None,
    requested_fields: list[str] | None = None,
    adset_ids: list[str] | None = None,
    ad_ids: list[str] | None = None,
) -> dict:
    return await bulk_get_insights(
        token, campaign_ids, since=since, until=until, time_range=date_preset, level="campaign",
        breakdown=breakdown, requested_fields=requested_fields, adset_ids=adset_ids, ad_ids=ad_ids,
    )


async def bulk_get_adset_insights(
    token: str,
    adset_ids: list,
    since: str | None = None,
    until: str | None = None,
    date_preset: str | None = None,
    breakdown: str | None = None,
    requested_fields: list[str] | None = None,
    ad_ids: list[str] | None = None,
) -> dict:
    return await bulk_get_insights(
        token, adset_ids, since=since, until=until, time_range=date_preset, level="adset",
        breakdown=breakdown, requested_fields=requested_fields, ad_ids=ad_ids,
    )


async def bulk_get_ad_insights(
    token: str,
    ad_ids: list,
    since: str | None = None,
    until: str | None = None,
    date_preset: str | None = None,
    breakdown: str | None = None,
    requested_fields: list[str] | None = None,
) -> dict:
    return await bulk_get_insights(
        token, ad_ids, since=since, until=until, time_range=date_preset, level="ad",
        breakdown=breakdown, requested_fields=requested_fields,
    )


# ---------------------------------------------------------------------------
# Auth / Login
# ---------------------------------------------------------------------------

def get_login_link(token: str | None = None) -> dict:
    return {
        "login_url": "https://www.facebook.com/v21.0/dialog/oauth",
        "instructions": (
            "Use your Meta for Developers app credentials to authenticate. "
            "Required permissions: ads_management, ads_read, business_management, "
            "pages_read_engagement. Set redirect_uri to your app callback URL."
        ),
        "required_permissions": [
            "ads_management",
            "ads_read",
            "business_management",
            "pages_read_engagement",
        ],
        "docs": "https://developers.facebook.com/docs/marketing-api/overview/authentication",
    }


# ---------------------------------------------------------------------------
# Budget Schedules
# ---------------------------------------------------------------------------

async def create_budget_schedule(
    token: str,
    campaign_id: str,
    budget_value: int,
    budget_value_type: str,
    time_start: int,
    time_end: int,
) -> dict:
    if time_end <= time_start:
        return _make_error("time_end must be after time_start", "INVALID_TIME_RANGE", "validation")
    data = {
        "budget_value": str(budget_value),
        "budget_value_type": budget_value_type,
        "time_start": str(time_start),
        "time_end": str(time_end),
    }
    return await _post(f"{campaign_id}/budget_schedules", token, data)


# ---------------------------------------------------------------------------
# Targeting Search
# ---------------------------------------------------------------------------

async def search_interests(token: str, query: str, limit: int) -> dict:
    return await _get(
        "search",
        token,
        {"type": "adinterest", "q": query, "limit": limit},
    )


async def get_interest_suggestions(
    token: str,
    interest_list: list,
    limit: int,
) -> dict:
    return await _get(
        "search",
        token,
        {
            "type": "adinterestsuggestion",
            "interest_list": json.dumps(interest_list),
            "limit": limit,
        },
    )


async def bulk_get_interest_suggestions(token: str, interest_lists: list, limit: int) -> list:
    requests = [
        {
            "method": "GET",
            "relative_url": f"search?type=adinterestsuggestion&interest_list={json.dumps(il)}&limit={limit}",
        }
        for il in interest_lists
    ]
    raw = await _batch(token, requests)
    return [
        {
            "interest_list": il,
            **(json.loads(r["body"]) if r["code"] == 200 else {"error": json.loads(r["body"])}),
        }
        for il, r in zip(interest_lists, raw)
    ]


async def validate_interests(
    token: str,
    interest_list: list | None = None,
    interest_fbid_list: list | None = None,
) -> dict:
    params: dict = {"type": "adinterestvalid"}
    if interest_list:
        params["interest_list"] = json.dumps(interest_list)
    if interest_fbid_list:
        params["interest_fbid_list"] = json.dumps(interest_fbid_list)
    return await _get("search", token, params)


async def search_behaviors(token: str, limit: int = 50) -> dict:
    return await _get(
        "search",
        token,
        {"type": "adTargetingCategory", "class": "behaviors", "limit": limit},
    )


async def search_demographics(
    token: str,
    demographic_class: str = "demographics",
    limit: int = 50,
) -> dict:
    return await _get(
        "search",
        token,
        {"type": "adTargetingCategory", "class": demographic_class, "limit": limit},
    )


async def search_geo_locations(
    token: str,
    query: str,
    location_types: list | None = None,
    limit: int = 25,
) -> dict:
    params: dict = {"type": "adgeolocation", "q": query, "limit": limit}
    if location_types:
        params["location_types"] = json.dumps(location_types)
    return await _get("search", token, params)



async def _get_page_token(token: str, page_id: str) -> tuple[str | None, dict | None]:
    """Exchange a user access token for a Page Access Token via /me/accounts.

    New Pages Experience requires a page token for most page-scoped API calls.
    Returns (page_token, None) on success or (None, error_dict) on failure.

    PAGED. This asked `_get` for one page of /me/accounts — Meta's default 25 —
    and reported every Page past the 25th as inaccessible. Live 2026-10-01: a
    user with 34 Pages published fine from `1084695098053129` (position 8) and
    could not get a token for `251514708209239` (position 34), which surfaced as
    "Instagram Account Is Missing", a Lead Ads ToS failure and a silently skipped
    Instant Form check — three unrelated-looking errors, one truncated list.
    """
    accounts = await _get_all(ME_ACCOUNTS_PATH, token, {"fields": "id,access_token"})
    if "error" in accounts:
        return None, accounts
    for page in accounts.get("data", []):
        if str(page.get("id")) == str(page_id):
            pt = page.get("access_token")
            if pt:
                return pt, None
    # Says how many Pages were searched. "not in your accessible pages" out of a
    # list that silently stopped at 25 sent a live diagnosis at the client's
    # permissions instead of our own pagination (2026-10-01); the count makes a
    # truncated list obvious.
    return None, _make_error(
        f"Page {page_id} not found among the "
        f"{len(accounts.get('data') or [])} Page(s) this user can access, or it "
        f"has no page token. Use meta_get_account_pages to list accessible page IDs.",
        "PAGE_TOKEN_NOT_FOUND",
    )


# ---------------------------------------------------------------------------
# Page Insights
# ---------------------------------------------------------------------------

async def get_page_insights(
    token: str,
    page_id: str,
    metrics: list[str] | None = None,
    period: str = "day",
    date_preset: str = "last_30d",
) -> dict:
    """Fetch organic page-level metrics from the Graph API /insights edge."""
    page_token, err = await _get_page_token(token, page_id)
    if err:
        return err

    default_metrics = [
        "page_post_engagements",
        "page_impressions_unique",
        "page_views_total",
        "page_video_views",
        "page_video_views_unique",
        "page_total_actions",
    ]
    metric_str = ",".join(metrics or default_metrics)
    result = await _get(
        f"{page_id}/insights",
        page_token,
        {
            "metric": metric_str,
            "period": period,
            "date_preset": date_preset,
        },
    )
    return _strip_paging_tokens(result)


async def get_page_posts(
    token: str,
    page_id: str,
    limit: int,
    fields: str | None = None,
) -> dict:
    """List posts published on a Facebook Page."""
    page_token, err = await _get_page_token(token, page_id)
    if err:
        return err
    default_fields = "id,message,story,created_time,full_picture,permalink_url"
    # `limit` is the caller's total — Meta caps one page at 100, so follow pages
    # until `limit` rows (has_more=true when the Page holds more).
    return await _get_all(
        f"{page_id}/posts",
        page_token,
        {"fields": fields or default_fields},
        page_size=min(limit, 100),
        max_rows=limit,
    )


async def get_post_comments(
    token: str,
    post_id: str,
    limit: int,
    summary: bool = True,
) -> dict:
    """Fetch comments on a specific post."""
    page_id = post_id.split("_")[0]
    page_token, err = await _get_page_token(token, page_id)
    if err:
        return err
    params: dict = {
        "fields": "id,message,from,created_time,like_count,comment_count",
    }
    if summary:
        params["summary"] = "true"
    # `limit` is the caller's total, followed across pages (see get_page_posts).
    return await _get_all(f"{post_id}/comments", page_token, params,
                          page_size=min(limit, 100), max_rows=limit)


async def get_post_reactions(
    token: str,
    post_id: str,
    limit: int,
    reaction_type: str = "TOTAL",
) -> dict:
    """
    Fetch reactions on a post.
    reaction_type: TOTAL | LIKE | LOVE | WOW | HAHA | SAD | ANGRY
    When TOTAL, returns a summary of all reaction counts.
    """
    page_id = post_id.split("_")[0]
    page_token, err = await _get_page_token(token, page_id)
    if err:
        return err
    params: dict = {"fields": "id,name,type", "summary": "true"}
    if reaction_type != "TOTAL":
        params["type"] = reaction_type
    # `limit` is the caller's total, followed across pages (see get_page_posts).
    return await _get_all(f"{post_id}/reactions", page_token, params,
                          page_size=min(limit, 100), max_rows=limit)


async def get_post_insights(
    token: str,
    post_id: str,
) -> dict:
    """Fetch per-post organic insights (impressions, reach, engagement)."""
    page_id = post_id.split("_")[0]
    page_token, err = await _get_page_token(token, page_id)
    if err:
        return err
    # Meta keeps retiring post metrics (post_engaged_users; post_impressions* -> post_media_view),
    # and one retired metric fails the whole request with (#100). Ask for each metric on its own
    # and keep the ones this Graph version still serves.
    metrics = (
        "post_media_view", "post_total_media_view_unique", "post_impressions", "post_impressions_unique",
        "post_reactions_by_type_total", "post_clicks", "post_video_views", "post_engaged_users",
    )
    results = await asyncio.gather(*(
        _get(f"{post_id}/insights", page_token, {"metric": m}) for m in metrics
    ))
    data, unsupported, other_error = [], [], None
    for m, res in zip(metrics, results):
        if isinstance(res, dict) and isinstance(res.get("data"), list):
            data.extend(res["data"])
        elif isinstance(res, dict) and "error" in res and "valid insights metric" in str(res["error"]):
            unsupported.append(m)
        else:
            other_error = other_error or res
    if not data and other_error is not None:
        return other_error
    return {"data": data, "unsupported_metrics": unsupported}


# ---------------------------------------------------------------------------
# Generic Search
# ---------------------------------------------------------------------------

def _is_campaign_search(q_lower: str, account_id: str | None) -> bool:
    return bool(account_id) or q_lower in ("campaign", "campaigns", "active", "paused")


async def _search_pages(token: str, q_lower: str) -> list:
    resp = await _get_all(ME_ACCOUNTS_PATH, token, {"fields": "id,name,category"})
    return [
        {"type": "page", **p}
        for p in resp.get("data", [])
        if q_lower in p.get("name", "").lower()
    ]


async def _search_campaigns(token: str, account_id: str, q_lower: str) -> list:
    resp = await get_campaigns(token, account_id, limit=100)
    return [
        {"type": "campaign", **c}
        for c in resp.get("data", [])
        if q_lower in c.get("name", "").lower() or not q_lower
    ]


async def search_targeting(
    token: str,
    query: str,
    targeting_type: str,
    limit: int = 20,
) -> dict:
    """Search Meta targeting options (interests, behaviors, geo_locations, etc.).

    Graph /search has no "interests" / "behaviors" types: free-text types are
    adinterest, adgeolocation, adeducationschool and adworkposition; the rest are
    browse-only adTargetingCategory classes, filtered here by `query`."""
    kind = (targeting_type or "").strip().lower()
    text_types = {
        "interests": "adinterest",
        "geo_locations": "adgeolocation",
        "education": "adeducationschool",
        "work_positions": "adworkposition",
    }
    if kind in text_types:
        return await _get("search", token, {"type": text_types[kind], "q": query, "limit": limit})
    # Category classes Graph serves directly; the US-only demographic groups live under "demographics".
    category = {
        "behaviors": "behaviors", "life_events": "life_events", "industries": "industries",
        "family_statuses": "family_statuses", "income": "income", "user_device": "user_device",
        "user_os": "user_os", "relationship_statuses": "demographics", "net_worth": "demographics",
        "home_ownership": "demographics", "generation": "demographics",
    }.get(kind)
    if category is None:
        return {"error": {"message": f"Unknown targeting_type '{targeting_type}'", "code": "INVALID_TARGETING_TYPE"}}
    res = await _get("search", token, {"type": "adTargetingCategory", "class": category, "limit": 1000})
    if isinstance(res, dict) and isinstance(res.get("data"), list):
        q = (query or "").strip().lower()
        hits = [r for r in res["data"] if not q or q in str(r.get("name", "")).lower()
                or q in str(r.get("description", "")).lower()
                or any(q in str(x).lower() for x in (r.get("path") or []))]
        return {"data": hits[:limit]}
    return res


async def search_detailed_targeting(token: str, account_id: str, query: str,
                                    limit: int = 25) -> dict:
    """Detailed-targeting search across EVERY type at once, for one ad account.

    `act_<id>/targetingsearch` returns each match with its `type` — the exact
    `flexible_spec` key it belongs under (interests, behaviors, user_adclusters,
    relationship_statuses, …) — so the caller never has to know the type first.
    """
    return await _get(f"{account_id}/targetingsearch", token, {"q": query, "limit": limit})


async def validate_targeting_ids(token: str, account_id: str, ids: list[str]) -> dict:
    """`act_<id>/targetingvalidation`: per id, its `type`, `name` and whether THIS
    account may use it (`valid`) — retired or region-restricted ids come back
    valid=false. Live 2026-10-08: interest/behavior/user_adclusters/family_statuses
    ids all came back typed; a made-up id came back valid=false, type=None."""
    return await _get(f"{account_id}/targetingvalidation", token,
                      {"id_list": json.dumps([str(i) for i in ids])})


async def create_lead_gen_form(
    token: str,
    page_id: str,
    name: str,
    questions: list,
    privacy_policy_url: str,
    headline: str | None = None,
    description: str | None = None,
    follow_up_action_url: str | None = None,
    context_card_title: str | None = None,
    context_card_description: str | None = None,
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
    data: dict = {
        "name": name,
        "questions": json.dumps(questions),
        "privacy_policy": json.dumps({"url": privacy_policy_url}),
        "locale": locale,
    }
    if is_optimized_for_quality is not None:
        # Higher intent (True) vs More volume (False). Meta wants a lowercase
        # string literal for this bool over the form-encoded edge.
        data["is_optimized_for_quality"] = "true" if is_optimized_for_quality else "false"
    if headline:
        data["headline"] = headline
    if description:
        data["description"] = description
    if follow_up_action_url:
        data["follow_up_action_url"] = follow_up_action_url
    # Intro card. Three things Meta insists on, all live-verified 2026-09-02:
    #   * the body goes in `content`, an ARRAY of strings. `description` is
    #     rejected outright — '(#100) Invalid keys "description" were found in
    #     param "context_card"' — which failed every lead row that created its
    #     own form (11 of them, while rows re-using an existing form passed).
    #   * `style` is mandatory once a card is present ("Context card style is
    #     not provided"), so it can no longer be hardcoded — the caller's choice
    #     (Paragraph / List) is honoured instead of silently discarded.
    #   * `content` is mandatory too ("Context card content is not provided"),
    #     so a title with no body is not a card Meta will take. We send no card
    #     at all rather than a rejected one.
    _card_style = {"paragraph": "PARAGRAPH_STYLE", "list": "LIST_STYLE"}.get(
        str(context_card_style or "").strip().lower().replace("_style", ""),
        "PARAGRAPH_STYLE" if context_card_style is None else "LIST_STYLE",
    )
    if context_card_description:
        context_card: dict = {
            "style": _card_style,
            # One bullet per line for LIST_STYLE; a paragraph card takes the
            # whole text as its single entry.
            "content": ([ln.strip() for ln in str(context_card_description).splitlines()
                         if ln.strip()]
                        if _card_style == "LIST_STYLE"
                        else [str(context_card_description)]),
        }
        if context_card_title:
            context_card["title"] = context_card_title
        if context_card_button_text:
            context_card["button_text"] = context_card_button_text
        data["context_card"] = json.dumps(context_card)
    elif context_card_title:
        logger.info(
            "create_lead_gen_form: context card skipped — Meta requires content "
            "alongside a title, and only a headline was given (form %s)", name,
        )
    # Thank-you screen. Meta's rules here are strict and interlocking, all
    # live-verified 2026-09-02:
    #   * the button key is `button_type`, NOT `cta_type` — '(#100) Invalid keys
    #     "cta_type" were found in param "thank_you_page"', which failed every
    #     lead row that built its own form.
    #   * `button_type` is MANDATORY once a thank-you page exists at all
    #     ("The parameter thank_you_page[button_type] is required").
    #   * `button_text` is mandatory for every type except NONE ("Button text is
    #     missing for Thank You Page").
    #   * VIEW_WEBSITE additionally needs website_url ("Website URL is missing"),
    #     and CALL_BUSINESS needs business_phone_number AND country_code
    #     ("Business phone number or country code is missing"); the number is
    #     validated for real, so a placeholder is refused (#192).
    # A button that cannot satisfy its own requirements degrades to NONE rather
    # than failing the whole row: a lead form with a plain thank-you screen is
    # worth far more to a bulk upload than no form at all.
    if (thank_you_title or thank_you_body or thank_you_website_url
            or thank_you_cta_type or thank_you_button_text):
        thank_you: dict = {}
        if thank_you_title:
            thank_you["title"] = thank_you_title
        if thank_you_body:
            thank_you["body"] = thank_you_body
        button = str(thank_you_cta_type or "NONE").strip().upper() or "NONE"
        missing = None
        if button != "NONE":
            if not thank_you_button_text:
                missing = "button text"
            elif button == "VIEW_WEBSITE" and not thank_you_website_url:
                missing = "website url"
            elif button == "CALL_BUSINESS" and not thank_you_phone:
                missing = "business phone number"
        if missing:
            logger.info(
                "create_lead_gen_form: thank-you button %s downgraded to NONE for "
                "form %s — Meta requires %s with it", button, name, missing,
            )
            button = "NONE"
        thank_you["button_type"] = button
        if button != "NONE":
            thank_you["button_text"] = thank_you_button_text
            if button == "VIEW_WEBSITE":
                thank_you["website_url"] = thank_you_website_url
            elif button == "CALL_BUSINESS":
                # The number carries its own country code (+91…), so nothing
                # else has to. Requiring a SEPARATE country_code — which no
                # column, field or caller ever supplied — silently rewrote every
                # CALL_BUSINESS button to NONE: the form published, the ad went
                # live, and the Call button the operator asked for was simply
                # absent (2 of 2 such rows, live 2026-09-16). Sent only when a
                # caller explicitly passes one.
                thank_you["business_phone_number"] = thank_you_phone
                if thank_you_country_code:
                    thank_you["country_code"] = thank_you_country_code
        data["thank_you_page"] = json.dumps(thank_you)

    # Form names are unique per Page FOR EVER — Meta only archives forms, never
    # deletes them — so a spreadsheet with fixed names works on its first run and
    # fails on every run after it ("Form Name already exists. Please enter a new
    # one.", 8 rows on the second upload of the same file). A bulk template
    # cannot carry a name that is unique per run, so the uniqueness has to
    # happen here: keep the caller's name when it is free, and add the shortest
    # distinguishing suffix when it is not.
    result = await _post(f"{page_id}/leadgen_forms", token, data)
    taken = "form name already exists" in json.dumps(
        result if isinstance(result, dict) else {}).lower()
    if not taken:
        return result
    base = str(name)[:180]
    for attempt in range(1, 6):
        suffix = " (%s)" % (int(time.time()) if attempt == 1
                            else "%s-%d" % (int(time.time()), attempt))
        data["name"] = base + suffix
        logger.info("create_lead_gen_form: %r already exists on page %s — retrying as %r",
                    name, page_id, data["name"])
        retry = await _post(f"{page_id}/leadgen_forms", token, data)
        if "form name already exists" not in json.dumps(
                retry if isinstance(retry, dict) else {}).lower():
            return retry
    return result

async def search(token: str, query: str, account_id: str | None = None) -> dict:
    q_lower = query.lower()
    matches: list = await _search_pages(token, q_lower)

    accounts_resp = await get_ad_accounts(token, limit=1000)
    for acc in accounts_resp.get("data", []):
        if q_lower in acc.get("name", "").lower():
            matches.append({"type": "ad_account", **acc})
        if _is_campaign_search(q_lower, account_id):
            target = account_id or acc.get("id")
            if target:
                matches.extend(await _search_campaigns(token, target, q_lower))

    return {"query": query, "matches": matches}


# ---------------------------------------------------------------------------
# A/B Testing (Split Tests)
# ---------------------------------------------------------------------------

async def create_ab_test(
    token: str,
    business_id: str,
    name: str,
    campaign_ids: list[str],
    end_time: str,
    start_time: str | None = None,
) -> dict:
    n = len(campaign_ids)
    base_pct = 100 // n
    remainder = 100 - (base_pct * n)
    cells = json.dumps([
        {
            "name": f"Cell {i + 1}",
            "treatment_percentage": base_pct + (remainder if i == n - 1 else 0),
            "campaigns": [cid],
        }
        for i, cid in enumerate(campaign_ids)
    ])
    # Times mean the ad account's clock (see _qualify_time). An ad study is
    # owned by a business, not an account, so take the zone from the campaigns
    # under test — they are all in the one account by definition of a split test.
    if _needs_account_tz(end_time) or _needs_account_tz(start_time):
        _acct = await _account_id_for_campaign(token, campaign_ids[0])
        end_time = await _qualify_time(token, _acct, end_time)
        start_time = await _qualify_time(token, _acct, start_time)
    data: dict = {
        "name": name,
        "type": "SPLIT_TEST",
        "cells": cells,
        "end_time": end_time,
    }
    if start_time:
        data["start_time"] = start_time
    return await _post(f"{business_id}/ad_studies", token, data)


async def get_ab_test(token: str, abtest_id: str) -> dict:
    return await _get(
        abtest_id,
        token,
        {
            "fields": (
                "id,name,type,status,cells,"
                "start_time,end_time,created_time,updated_time"
            )
        },
    )
