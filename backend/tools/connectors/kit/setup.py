"""The setup contract: how every ad platform connector hands its campaign setup to venxr's quality checks.

Each ad platform connector (where campaigns are set up: not analytics or measurement tools) has one read tool,
`get_setup`, with the same arguments and the same answer. venxr's QC engine (backend modules/qc) knows nothing
about any platform: it reads this shape, turns it into facts and checks the person's rules against them. Adding
a platform = implementing `get_setup` in its connector + its field list in backend modules/qc/platforms/<name>.py.

Arguments (keep these names; the account argument is the connector's own `account_key`):
    <account_key>: str              the account to read (check it with connector.allow())
    levels: list[str] | None        any of "campaign", "adset", "ad" (default all three). "adset" is venxr's middle
                                    level: ad set (Meta), ad group (Google, Microsoft, Amazon, Pinterest, TTD, SA360),
                                    line item (DV360, X), campaign (LinkedIn), ad squad (Snapchat), placement (CM360)
    campaign_ids / adset_ids / ad_ids: list[str] | None   only these (and, for parents, what's under them)
    statuses: list[str] | None      configured statuses to include, in the shared words below (default ACTIVE+PAUSED)
    max_ads: int = 5000             stop reading ads after this many and say so with truncated=True
    deadline: float | None          the time budget (pass deadline_arg="deadline" to @connector.tool)
    include: list[str] | None       optional: data groups the check's rules need, read only when asked (QC asks for what its rules use):
                                      delivery_7d        delivery_7d on ad sets and ads (below)
                                      delivery_estimate  delivery_estimate on ad sets
                                      tracking           tracking on ad sets
                                      catalog            catalog on campaigns
                                    A connector that takes it says so with INCLUDE_ARG = "include" in backend modules/qc/platforms/<name>.py;
                                    one that doesn't simply leaves those keys out (rules on them are "not checked" there).
    + the connector's usual extra account arguments (login_customer_id, region, ...).

Answer (setup_result() below builds and checks it):
    {"<account_key>": id, "currency": "INR" | None, "campaigns": [...], "adsets": [...], "ads": [...],
     "truncated": bool, "labels": {"campaign": "Campaign group", "adset": "Campaign", "ad": "Creative"}}
    Optional: "notes": [why part of the account couldn't be read], "unread_levels": ["ad"] for a level the connector
    can't read at all (its parents' counts of it are then unknown, never 0).
    An ad may carry extra={"link_unread": "why"} when its landing page was read but the URL parameters / suffix added to it
    were not: its UTM rules are then "not checked", never failed.

Every object carries the SHARED keys it has (leave out, or None, what the platform doesn't have: QC then
reports "not checked" for a rule that needs it, never a pass). Money is in the account's currency, in major
units (rupees, not paise or micros). Dates are YYYY-MM-DD (or ISO date-time).
    all levels: id, name, status, delivery, extra
        status    the configured status in shared words: ACTIVE, PAUSED, REMOVED (deleted / archived), DRAFT
        delivery  the platform's own serving / effective status, uppercase (e.g. ELIGIBLE, LIMITED, CAMPAIGN_PAUSED)
        extra     {platform field: value} for anything else worth checking; the key is its name and the value its type
                  (a rule about it is judged by the model from the connector's own data)
    campaign: objective, bid_strategy, daily_budget, lifetime_budget, start, end
    adset:    campaign_id, objective, optimization_goal, bid_strategy, bid_amount, daily_budget, lifetime_budget,
              start, end, countries, regions, cities, languages, age_min, age_max, genders ("all"|"men"|"women"),
              devices, placements, audiences, excluded_audiences, frequency_cap (bool)
    ad:       campaign_id, adset_id, review_status, format, headline, body, cta, link_url, url_parameters,
              tracking_template, display_url
        review_status  APPROVED, PENDING, REJECTED or LIMITED (approved with limits), from the platform's policy /
                       approval status
        link_url       the final landing page URL as written (with its query string, if any)
        url_parameters the separate URL-parameters / final-URL-suffix field, when the platform has one
        tracking_template  a click-tracking template (Google ValueTrack, Microsoft, SA360), when there is one
Optional keys, for rules on how a setup delivers and what an ad shows (leave out what the platform doesn't have; send what it has even when
empty, e.g. schedule [] for "runs all day"):
    campaign: automation_type   the platform's fully automated campaign type in its own words; None for one set up by hand
              catalog           {"id", "owner": "own" | "partner"} the product catalog it advertises from ({} when it uses none); partner =
                                another business's catalog (collaborative / retail-media ads)
    adset:    learning_status   LEARNING, LEARNED or LIMITED
              daily_spend_cap, lifetime_spend_cap   its own spending limits (major units)
              schedule          [{"days": ["Mon", ...], "start": "HH:MM", "end": "HH:MM"}]; [] = runs all day
              audience_list     [{"name", "kind" (WEBSITE, CUSTOMER_LIST, ENGAGEMENT, LOOKALIKE, APP, OFFLINE ...), "retention_days",
                                  "lookalike_pct", "excluded": bool}] for every audience it includes or excludes
              pixel_last_fired  when its tracking pixel / tag / dataset last received an event (ISO date-time)
              delivery_7d       {"impressions", "reach", "frequency", "spend"} for the last 7 days (zeros when it didn't serve)
              delivery_estimate {"cost_per_result", "results_per_day"}: the platform's forecast at its budget (major units)
              tracking          {"server_events": bool, "browser_events": bool, "last_fired"}: what its pixel / tag / dataset received in
                                the last 7 days (server events = Conversions API or server-to-server tracking)
              interests         detailed targeting items (interests, behaviours, topics, keywords as the platform targets them)
    ad:       media             [{"type": "image" | "video", "width", "height", "length_s", "captions": bool, "status", "thumbnail"}] for
                                every image and video it uses (each carousel card, each variant of a flexible / dynamic ad); None for what
                                couldn't be read. status: ACTIVE, DELETED, EXPIRED, PROCESSING or ERROR in the account's library;
                                thumbnail (videos): custom (chosen or uploaded by the advertiser) or auto (made by the platform)
              catalog_set       the product catalog set a catalog ad shows (id)
              updated           when the ad was last changed (ISO date-time)
              delivery_7d       as on the ad set, plus quality_ranking, engagement_rate_ranking, conversion_rate_ranking when the
                                platform ranks ads (ABOVE_AVERAGE, AVERAGE, BELOW_AVERAGE[_<bottom %>], UNKNOWN)
Lists are lists of plain strings (names, not ids, where the platform gives names), except the optional shapes above."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, TypeVar

from kit import ToolError

T, R = TypeVar("T"), TypeVar("R")


async def bounded(items: Sequence[T], read: Callable[[T], Awaitable[R]], limit: int = 5) -> list[R]:
    """`read` of every item, at most `limit` at a time, the answers in the order of the items. The first error is
    raised as it is (callers catch ToolError / ApiError) and the reads not yet started are stopped."""
    gate = asyncio.Semaphore(limit)

    async def one(x: T) -> R:
        async with gate:
            return await read(x)
    tasks = [asyncio.ensure_future(one(x)) for x in items]
    try:
        return list(await asyncio.gather(*tasks))
    except BaseException:
        for t in tasks:
            t.cancel()
        raise

LEVELS = ("campaign", "adset", "ad")
STATUSES = ("ACTIVE", "PAUSED", "REMOVED", "DRAFT")
DEFAULT_STATUSES = ("ACTIVE", "PAUSED")
REVIEW = ("APPROVED", "PENDING", "REJECTED", "LIMITED")

SHARED: dict[str, set[str]] = {
    "campaign": {"id", "name", "status", "delivery", "extra", "objective", "bid_strategy", "daily_budget",
                 "lifetime_budget", "start", "end", "automation_type", "catalog"},
    "adset": {"id", "name", "status", "delivery", "extra", "campaign_id", "objective", "optimization_goal",
              "bid_strategy", "bid_amount", "daily_budget", "lifetime_budget", "start", "end", "countries", "regions",
              "cities", "languages", "age_min", "age_max", "genders", "devices", "placements", "audiences",
              "excluded_audiences", "frequency_cap", "learning_status", "daily_spend_cap", "lifetime_spend_cap", "schedule",
              "audience_list", "pixel_last_fired", "delivery_7d", "delivery_estimate", "tracking", "interests"},
    "ad": {"id", "name", "status", "delivery", "extra", "campaign_id", "adset_id", "review_status", "format",
           "headline", "body", "cta", "link_url", "url_parameters", "tracking_template", "display_url", "media", "catalog_set",
           "updated", "delivery_7d"},
}
_LIST_KEYS = {"countries", "regions", "cities", "languages", "devices", "placements", "audiences", "excluded_audiences", "interests"}


def levels_arg(levels: list[str] | None) -> list[str]:
    out = [lv for lv in (levels or LEVELS) if lv in LEVELS]
    if not out:
        raise ToolError(f"levels: any of {', '.join(LEVELS)}.")
    return out


def statuses_arg(statuses: list[str] | None) -> set[str]:
    out = {str(s).upper() for s in (statuses or DEFAULT_STATUSES)}
    bad = out - set(STATUSES)
    if bad:
        raise ToolError(f"statuses: any of {', '.join(STATUSES)} (not {', '.join(sorted(bad))}).")
    return out


def shared_status(raw: Any, mapping: dict[str, str] | None = None) -> str | None:
    """A platform status in the shared words. `mapping` adds the platform's own words (e.g. {"ENABLED": "ACTIVE"})."""
    if raw is None or raw == "":
        return None
    s = str(raw).upper()
    base = {"ACTIVE": "ACTIVE", "ENABLED": "ACTIVE", "RUNNING": "ACTIVE", "ENTITY_STATUS_ACTIVE": "ACTIVE",
            "PAUSED": "PAUSED", "INACTIVE": "PAUSED", "ENTITY_STATUS_PAUSED": "PAUSED", "SUSPENDED": "PAUSED",
            "REMOVED": "REMOVED", "DELETED": "REMOVED", "ARCHIVED": "REMOVED", "ENTITY_STATUS_ARCHIVED": "REMOVED",
            "CANCELED": "REMOVED", "CANCELLED": "REMOVED", "COMPLETED": "REMOVED",
            "DRAFT": "DRAFT", "ENTITY_STATUS_DRAFT": "DRAFT", "PENDING": "DRAFT"}
    return (mapping or {}).get(s) or base.get(s) or s


NO_END_FROM = "2037-01-01"      # Google (Ads, SA360) says "no end date" as 2037-12-30: a date from this year on is not an end


def end_day(raw: Any) -> str | None:
    """An end date as YYYY-MM-DD, or None when there is none (empty, or Google's far-future "runs until stopped")."""
    day = str(raw or "")[:10]
    return None if not day or day >= NO_END_FROM else day


def cut(what: str, limit: int) -> None:
    """Say that a list read stopped at a limit with more left: the setup answer is then truncated=True and carries a note, so QC treats counts
    and peers as unknown (never low) instead of judging a part as the whole. Every connector's page loop calls this when it runs out of pages."""
    from kit import current
    try:
        call = current()
    except ToolError:
        return                                  # outside a tool call (a test of a helper): nothing to tell
    call.cut = True
    msg = f"Only the first {limit:,} {what} were read (the rest were left out)."
    if msg not in call.notes:
        call.notes.append(msg)


def keep(obj_status: str | None, wanted: set[str]) -> bool:
    return obj_status is None or obj_status in wanted


def obj(level: str, **fields: Any) -> dict[str, Any]:
    """One setup object: only shared keys (anything else goes in extra=); empty values dropped."""
    unknown = set(fields) - SHARED[level]
    if unknown:
        raise ValueError(f"{level}: not shared keys {sorted(unknown)}; put them in extra=")
    out: dict[str, Any] = {}
    for k, v in fields.items():
        if v is None or v == "" or (k == "extra" and not v):
            continue
        if k in _LIST_KEYS:
            v = [str(x) for x in (v if isinstance(v, (list, tuple, set)) else [v]) if x not in (None, "")]
        elif k in ("id", "campaign_id", "adset_id"):
            v = str(v)
        out[k] = v
    if "id" not in out:
        raise ValueError(f"{level} object without an id")
    out.setdefault("name", out["id"])
    return out


def setup_result(account_key: str, account_id: str, *, currency: str | None, labels: dict[str, str],
                 campaigns: list[dict[str, Any]] | None = None, adsets: list[dict[str, Any]] | None = None,
                 ads: list[dict[str, Any]] | None = None, truncated: bool = False) -> dict[str, Any]:
    return {account_key: account_id, "currency": currency, "labels": {lv: labels.get(lv, lv) for lv in LEVELS},
            "campaigns": campaigns or [], "adsets": adsets or [], "ads": ads or [], "truncated": bool(truncated)}
