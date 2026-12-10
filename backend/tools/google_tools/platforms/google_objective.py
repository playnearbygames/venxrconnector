"""
Normalising a Google campaign's OBJECTIVE from the evidence the API gives.

WHY THIS FILE EXISTS. Google's API has no `campaign.objective`. The objective a
user picked in the Google Ads UI ("Sales", "Leads", "Website traffic", …) is not
stored on the campaign and is not readable back. What IS readable is the
campaign's conversion-goal configuration, its subtype and its bidding strategy —
and those describe what the campaign actually optimises for, which is the thing
the objective was choosing in the first place.

WHAT THIS IS NOT. It is NOT a mapping from `advertising_channel_type`. A Search
campaign can optimise for sales, leads, traffic or nothing at all; a Performance
Max campaign can be a store-visits campaign. Channel type is a SEPARATE
dimension, filtered separately, and it is deliberately not an input here —
deriving the objective from it would make the two filters one filter wearing two
labels, which is exactly the bug this replaces.

HONESTY ABOUT THE GAPS. Two outcomes exist for campaigns the evidence does not
settle, and they are NOT the same thing:

  NO_GUIDANCE   Evidence is present and positively shows the campaign optimises
                toward nothing — goals exist but none are biddable, or there is
                no goal at any level and no setting that implies one. This is a
                REAL Google state ("create a campaign without a goal's
                guidance"), not a failure to look.

  UNCLASSIFIED  We could not read the evidence, or we read it and it says
                something this module does not recognise. An internal state,
                never presented as a Google objective.

Collapsing those two would be the easy thing and the wrong one: the first is a
finding, the second is an absence of one.
"""

from __future__ import annotations

# ── the normalised vocabulary ────────────────────────────────────────────────

SALES = "SALES"
LEADS = "LEADS"
WEBSITE_TRAFFIC = "WEBSITE_TRAFFIC"
APP_PROMOTION = "APP_PROMOTION"
VIDEO_VIEWS = "VIDEO_VIEWS"
LOCAL_STORE_VISITS = "LOCAL_STORE_VISITS"
NO_GUIDANCE = "NO_GUIDANCE"
UNCLASSIFIED = "UNCLASSIFIED"

#: Display order, funnel-ish, with the two "we don't know" states last.
ORDER = (
    SALES, LEADS, WEBSITE_TRAFFIC, APP_PROMOTION, VIDEO_VIEWS,
    LOCAL_STORE_VISITS, NO_GUIDANCE, UNCLASSIFIED,
)

#: `ConversionActionCategory` → objective. Only categories whose meaning is
#: unambiguous appear; anything absent falls through to UNCLASSIFIED rather
#: than being forced into the nearest bucket.
#:
#: ENGAGEMENT and DEFAULT are deliberately NOT here. "Default" is Google's
#: placeholder for an unconfigured action and says nothing about intent, and
#: ENGAGEMENT spans YouTube engagement and on-site engagement, which are
#: different objectives.
_CATEGORY = {
    # Sales
    "PURCHASE": SALES,
    "ADD_TO_CART": SALES,
    "BEGIN_CHECKOUT": SALES,
    "SUBSCRIBE_PAID": SALES,
    "STORE_SALE": SALES,
    # Leads
    "SUBMIT_LEAD_FORM": LEADS,
    "PHONE_CALL_LEAD": LEADS,
    "IMPORTED_LEAD": LEADS,
    "QUALIFIED_LEAD": LEADS,
    "CONVERTED_LEAD": LEADS,
    "BOOK_APPOINTMENT": LEADS,
    "REQUEST_QUOTE": LEADS,
    "SIGNUP": LEADS,
    "CONTACT": LEADS,
    # Website traffic
    "PAGE_VIEW": WEBSITE_TRAFFIC,
    "OUTBOUND_CLICK": WEBSITE_TRAFFIC,
    # Local
    "STORE_VISIT": LOCAL_STORE_VISITS,
    # App — only when the goal actually originates in an app (see below).
    "DOWNLOAD": APP_PROMOTION,
}

#: When two biddable goals disagree, the more specific intent wins. Google's own
#: UI resolves a mixed set the same way: a campaign bidding toward purchases AND
#: page views is a sales campaign that also counts traffic.
_PRECEDENCE = (
    LOCAL_STORE_VISITS, APP_PROMOTION, SALES, LEADS, WEBSITE_TRAFFIC,
)

#: Subtypes that identify a campaign family outright. These are campaign
#: SETTINGS, not the channel type — an app campaign is an app campaign whether
#: its channel reads MULTI_CHANNEL or APP.
_APP_SUBTYPES = {"APP_CAMPAIGN", "APP_CAMPAIGN_FOR_ENGAGEMENT",
                 "APP_CAMPAIGN_FOR_PRE_REGISTRATION"}
_LOCAL_SUBTYPES = {"LOCAL_CAMPAIGN"}

#: Paying per view or per thousand impressions is a positive statement that the
#: campaign is bought on views/reach rather than on a conversion. These strategies
#: are only settable on video campaigns, so they identify the family without
#: reading the channel type.
#:
#: MANUAL_CPV is the long-standing manual counterpart to TARGET_CPV and is
#: still what many video campaigns run on. Leaving it out sent every views
#: campaign with no conversion goal to NO_GUIDANCE ("no conversion goal at
#: campaign or customer level"), which reads as misconfiguration for a
#: campaign that is working exactly as intended.
_VIEW_BIDDING = {"TARGET_CPV", "MANUAL_CPV", "TARGET_CPM"}


def _goal_objective(goal: dict) -> str | None:
    """One goal's objective, or None if its category says nothing usable."""
    category = str(goal.get("category") or "").upper()
    objective = _CATEGORY.get(category)
    # `==`, not `is`: this only ever worked because both sides happened to be
    # the same constant object from `_CATEGORY`. A value built at runtime or
    # deserialised would compare False and silently skip the origin check.
    if objective == APP_PROMOTION:
        # A DOWNLOAD goal measured on a website is a file download, not an app
        # install. The origin is what separates them.
        if str(goal.get("origin") or "").upper() != "APP":
            return None
    return objective


def classify(campaign: dict) -> tuple[str, str]:
    """`(objective, reason)` for one campaign.

    `campaign` carries the evidence, never the channel type:

        goals                 the campaign's EFFECTIVE conversion goals, each
                              {category, origin, biddable, goal_config_level}.
                              Inherited customer-level goals belong in this list
                              — a campaign bidding toward an account default is
                              still bidding toward it.
        goals_known           False when the goal lookup failed. Distinguishes
                              "no goals" from "we never found out".
        advertising_channel_sub_type, bidding_strategy_type

    `reason` is the evidence that decided it, kept so a surprising answer can be
    argued with rather than just disbelieved.
    """
    if not campaign.get("goals_known", True):
        return UNCLASSIFIED, "conversion goals could not be read"

    # ── 0. Subtypes that settle the family outright ──
    #
    # CHECKED BEFORE THE GOALS, because for these two the subtype IS the
    # objective. In the Google Ads UI every app campaign objective is "App
    # promotion"; the in-app event it bids toward is what it optimises for
    # WITHIN that objective, not a different objective. Reading goals first
    # meant an APP_CAMPAIGN bidding on in-app purchases came out as SALES,
    # and one with an in-app action this map does not know came out as
    # UNCLASSIFIED — both wrong for a campaign whose type is not in doubt.
    sub_type = str(campaign.get("advertising_channel_sub_type") or "").upper()
    if sub_type in _APP_SUBTYPES:
        return APP_PROMOTION, f"campaign subtype {sub_type}"
    if sub_type in _LOCAL_SUBTYPES:
        return LOCAL_STORE_VISITS, f"campaign subtype {sub_type}"

    goals = campaign.get("goals") or []
    biddable = [g for g in goals if g.get("biddable")]

    # ── 1. What the campaign BIDS toward. The strongest evidence there is. ──
    if biddable:
        found, unreadable = [], []
        for goal in biddable:
            objective = _goal_objective(goal)
            (found if objective else unreadable).append(objective or goal)
        picked = [o for o in _PRECEDENCE if o in found]
        if picked:
            categories = ", ".join(sorted({
                str(g.get("category")) for g in biddable
            }))
            level = "customer" if all(
                str(g.get("goal_config_level") or "").upper() == "CUSTOMER"
                for g in biddable
            ) else "campaign"
            return picked[0], f"biddable goal(s) at {level} level: {categories}"
        if unreadable:
            # It optimises toward SOMETHING, and we do not know what. That is
            # not "no guidance" — the guidance exists and is unreadable here.
            categories = ", ".join(sorted({
                str(g.get("category")) for g in unreadable if isinstance(g, dict)
            }))
            return UNCLASSIFIED, f"unrecognised biddable goal(s): {categories}"

    # ── 2. Settings that identify a family with no conversion goal at all ──
    # (the subtype half of this now runs first — see step 0)
    bidding = str(campaign.get("bidding_strategy_type") or "").upper()
    if bidding in _VIEW_BIDDING:
        return VIDEO_VIEWS, f"bidding strategy {bidding}"

    # ── 3. Positively nothing to optimise toward ──
    if goals:
        return NO_GUIDANCE, "goals are observation-only (none biddable)"
    return NO_GUIDANCE, "no conversion goal at campaign or customer level"


def effective_goals(campaign_goals: list[dict], customer_goals: list[dict],
                    goal_config_level: str | None) -> list[dict]:
    """The goals a campaign actually bids toward.

    Google stores these in two places and a third field decides which applies:
    `conversion_goal_campaign_config.goal_config_level` reads CUSTOMER when the
    campaign uses the account defaults and CAMPAIGN when it overrides them.
    Reading only `campaign_conversion_goal` therefore reports "no goals" for
    every campaign on the account default, which is most of them.
    """
    if str(goal_config_level or "").upper() == "CUSTOMER":
        return [{**g, "goal_config_level": "CUSTOMER"} for g in customer_goals]
    return campaign_goals
