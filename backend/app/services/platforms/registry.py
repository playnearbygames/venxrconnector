"""What each platform is, described once: the connect routes, the dashboard, the account picker and the MCP
gateway all read SPECS.

Sign-in kinds (`provider`):
- OAuth 2 ("google", "amazon", "microsoft", "linkedin", "snapchat", "pinterest", "flipkart", "adobe"): the
  platform's consent page, then back to GET /oauth/callback;
- "x": OAuth 1.0a. X's tokens don't expire, so there is no refresh;
- "token": no OAuth for third-party apps, so the person pastes an API token made in the platform;
- "shopify": a store's own app (client ID and secret), traded for 24-hour tokens.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from app.core.config import Settings, get_settings
from app.services.connections import ProviderError

OAUTH2 = ("google", "amazon", "microsoft", "linkedin", "snapchat", "pinterest", "flipkart", "adobe")
FORM_PROVIDERS = ("token", "shopify")  # connected from a form on the dashboard, not a sign-in page

KIND_TITLES = {
    "ads": "Ad platforms",
    "analytics": "Analytics",
    "attribution": "App attribution",
    "verification": "Brand safety and verification",
    "commerce": "Commerce",
    "seo": "Organic search",
}


@dataclass(frozen=True)
class Spec:
    key: str  # = the connector's folder in backend/tools/connectors
    name: str
    kind: str  # a key of KIND_TITLES
    provider: str  # how people sign in (module docstring)
    about: str  # one line for the dashboard: what the AI can do with it
    color: str  # brand colour for the platform's badge
    short: str  # one letter for the badge
    account_word: str  # what one account is called there
    levels: dict[str, str]  # the platform's own words for account / campaign / ad set / ad
    list_tool: str = "list_accounts"  # connector tool listing what a login can see
    list_key: str = "accounts"  # ...and the key holding that list in its answer
    scopes: tuple[str, ...] = ()
    extra: Callable[[Settings], dict[str, str]] = field(default=lambda s: {})  # headers besides the token
    setup_hint: str = ""  # token platforms: where the person makes the token
    token_label: str = "API token"

    @property
    def connect(self) -> str:
        """How the dashboard connects it: "oauth" (a sign-in page), "token" or "shopify" (a form)."""
        return self.provider if self.provider in FORM_PROVIDERS else "oauth"


def _google(*scopes: str) -> tuple[str, ...]:
    return ("openid", "email", *(f"https://www.googleapis.com/auth/{s}" for s in scopes))


ADS_LEVELS = {"account": "Account", "campaign": "Campaign", "adset": "Ad group", "ad": "Ad"}

_ALL = [
    # ---- Ad platforms ----
    Spec(
        key="dv360",
        name="Display & Video 360",
        kind="ads",
        provider="google",
        about="Advertisers, campaigns, insertion orders and line items; performance and reach reports; edits.",
        color="#34a853",
        short="D",
        account_word="advertiser",
        levels={"account": "Advertiser", "campaign": "Campaign", "adset": "Insertion order", "ad": "Line item"},
        list_tool="list_advertisers",
        list_key="advertisers",
        scopes=_google("display-video", "doubleclickbidmanager"),
    ),
    Spec(
        key="cm360",
        name="Campaign Manager 360",
        kind="ads",
        provider="google",
        about="Advertisers, campaigns, placements and ads; delivery and conversion reports.",
        color="#1e8e3e",
        short="C",
        account_word="advertiser",
        levels={"account": "Advertiser", "campaign": "Campaign", "adset": "Placement", "ad": "Ad"},
        scopes=_google("dfareporting"),
    ),
    Spec(
        key="sa360",
        name="Search Ads 360",
        kind="ads",
        provider="google",
        about="Search accounts across engines, campaigns, ad groups and ads; performance reports.",
        color="#4285f4",
        short="S",
        account_word="account",
        levels=ADS_LEVELS,
        scopes=_google("doubleclicksearch"),
    ),
    Spec(
        key="amazon_ads",
        name="Amazon Ads",
        kind="ads",
        provider="amazon",
        about="Sponsored Products, Brands and Display, plus DSP: reports, portfolios and budget or bid changes.",
        color="#ff9900",
        short="Z",
        account_word="profile",
        levels={"account": "Profile", "campaign": "Campaign", "adset": "Ad group", "ad": "Ad"},
        list_tool="list_profiles",
        list_key="profiles",
        scopes=("advertising::campaign_management",),
        extra=lambda s: {"X-Client-Id": s.amazon_client_id},
    ),
    Spec(
        key="microsoft_ads",
        name="Microsoft Ads",
        kind="ads",
        provider="microsoft",
        about="Bing search accounts, campaigns, ad groups and ads; performance reports.",
        color="#00809d",
        short="B",
        account_word="account",
        levels=ADS_LEVELS,
        scopes=("openid", "email", "offline_access", "https://ads.microsoft.com/msads.manage"),
        extra=lambda s: {"X-Developer-Token": s.microsoft_ads_developer_token},
    ),
    Spec(
        key="linkedin_ads",
        name="LinkedIn Ads",
        kind="ads",
        provider="linkedin",
        about="Ad accounts, campaign groups, campaigns and creatives; performance reports.",
        color="#0a66c2",
        short="L",
        account_word="ad account",
        levels={"account": "Ad account", "campaign": "Campaign group", "adset": "Campaign", "ad": "Ad"},
        scopes=("r_ads", "r_ads_reporting"),
    ),
    Spec(
        key="snapchat_ads",
        name="Snapchat Ads",
        kind="ads",
        provider="snapchat",
        about="Ad accounts, campaigns, ad squads and ads; performance reports.",
        color="#c6a700",
        short="S",
        account_word="ad account",
        levels={"account": "Ad account", "campaign": "Campaign", "adset": "Ad set", "ad": "Ad"},
        scopes=("snapchat-marketing-api",),
    ),
    Spec(
        key="x_ads",
        name="X Ads",
        kind="ads",
        provider="x",
        about="Ad accounts, campaigns, ad groups and ads on X; performance reports.",
        color="#111111",
        short="X",
        account_word="ad account",
        levels=ADS_LEVELS,
        extra=lambda s: {"X-Consumer-Key": s.x_consumer_key, "X-Consumer-Secret": s.x_consumer_secret},
    ),
    Spec(
        key="pinterest_ads",
        name="Pinterest Ads",
        kind="ads",
        provider="pinterest",
        about="Ad accounts, campaigns, ad groups and ads; performance reports.",
        color="#e60023",
        short="P",
        account_word="ad account",
        levels=ADS_LEVELS,
        scopes=("ads:read", "user_accounts:read"),
    ),
    Spec(
        key="trade_desk",
        name="The Trade Desk",
        kind="ads",
        provider="token",
        about="Advertisers, campaigns, ad groups and creatives; performance reports.",
        color="#0072ce",
        short="T",
        account_word="advertiser",
        levels={"account": "Advertiser", "campaign": "Campaign", "adset": "Ad group", "ad": "Creative"},
        setup_hint="In The Trade Desk: your profile > Manage API tokens > Generate token, Application: Platform API.",
    ),
    Spec(
        key="chatgpt_ads",
        name="ChatGPT Ads",
        kind="ads",
        provider="token",
        about="Campaigns, ad groups and ads in ChatGPT; reports, change history, and edits or new ads.",
        color="#10a37f",
        short="C",
        account_word="ad account",
        levels=ADS_LEVELS,
        setup_hint="In ChatGPT Ads Manager, an admin of the ad account creates an API key. A key covers one account.",
        token_label="API key",
    ),
    Spec(
        key="flipkart_ads",
        name="Flipkart Ads",
        kind="ads",
        provider="flipkart",
        about="Campaigns, ad groups and products; sales and retail reports, and edits or new ad groups.",
        color="#2874f0",
        short="F",
        account_word="ad account",
        levels={"account": "Ad account", "campaign": "Campaign", "adset": "Ad group", "ad": "Product"},
        scopes=("reporting", "campaign_management"),
    ),
    # ---- Analytics ----
    Spec(
        key="ga4",
        name="Google Analytics 4",
        kind="analytics",
        provider="google",
        about="Properties, their dimensions and metrics, and any GA4 report.",
        color="#e37400",
        short="A",
        account_word="property",
        levels={"account": "Property", "campaign": "Campaign"},
        list_tool="list_properties",
        list_key="properties",
        scopes=_google("analytics.readonly"),
    ),
    Spec(
        key="adobe_analytics",
        name="Adobe Analytics",
        kind="analytics",
        provider="adobe",
        about="Report suites, dimensions, metrics, segments and freeform reports.",
        color="#eb1000",
        short="A",
        account_word="report suite",
        levels={"account": "Report suite"},
        list_tool="list_report_suites",
        list_key="report_suites",
        scopes=(
            "openid",
            "AdobeID",
            "read_organizations",
            "additional_info.projectedProductContext",
            "additional_info.job_function",
            "offline_access",
        ),
        extra=lambda s: {"X-Api-Key": s.adobe_client_id},
    ),
    # ---- App attribution ----
    Spec(
        key="appsflyer",
        name="AppsFlyer",
        kind="attribution",
        provider="token",
        about="Apps, installs and in-app events by media source and campaign.",
        color="#00c2a8",
        short="F",
        account_word="app",
        levels={"account": "App", "campaign": "Media source and campaign"},
        setup_hint="In AppsFlyer (an admin): your email > Security center > AppsFlyer API tokens > API token (V2).",
    ),
    Spec(
        key="adjust",
        name="Adjust",
        kind="attribution",
        provider="token",
        about="Apps, installs and events by network and campaign.",
        color="#1a1b4b",
        short="J",
        account_word="app",
        levels={"account": "App", "campaign": "Network and campaign"},
        setup_hint="In Adjust: Settings > Account settings > My profile > User details > API token.",
    ),
    # ---- Brand safety and verification ----
    Spec(
        key="doubleverify",
        name="DoubleVerify",
        kind="verification",
        provider="token",
        about="Brand safety, fraud, viewability and in-geo reports by advertiser, campaign and placement.",
        color="#3b2dbf",
        short="V",
        account_word="advertiser",
        levels={"account": "Advertiser", "campaign": "Campaign", "adset": "Placement"},
        setup_hint="In DoubleVerify Pinnacle: Analytics > Data API > Create new token, and pick the reporting "
        "programs it can read.",
    ),
    # ---- Commerce ----
    Spec(
        key="shopify",
        name="Shopify",
        kind="commerce",
        provider="shopify",
        about="Store sales, orders and products, and ShopifyQL reports.",
        color="#5e8e3e",
        short="S",
        account_word="store",
        levels={"account": "Store"},
        setup_hint="In your Shopify Dev Dashboard: create an app with the Admin API scopes read_reports, read_orders "
        "and read_products, release a version and install it on your store. Then copy the app's client ID and "
        "secret from its Settings page.",
    ),
    # ---- Organic search ----
    Spec(
        key="search_console",
        name="Google Search Console",
        kind="seo",
        provider="google",
        about="Sites, search queries and pages, URL inspection and sitemaps.",
        color="#4285f4",
        short="S",
        account_word="property",
        levels={"account": "Property"},
        list_tool="list_sites",
        list_key="sites",
        scopes=_google("webmasters.readonly"),
    ),
    Spec(
        key="ahrefs",
        name="Ahrefs",
        kind="seo",
        provider="token",
        about="Site Explorer, Keywords Explorer, SERP and rank tracking through the Ahrefs API.",
        color="#ff8800",
        short="H",
        account_word="workspace",
        levels={"account": "Workspace"},
        setup_hint="In Ahrefs (a workspace owner or admin): Account settings > API keys > Create API key. Give the "
        "key a monthly unit limit there: every Ahrefs API call spends units.",
        token_label="API key",
    ),
]
SPECS: dict[str, Spec] = {s.key: s for s in _ALL}


# Every platform a connection or tool call can belong to (Meta and Google Ads plus every connector), with its name.
LABELS: dict[str, str] = {"meta": "Meta Ads", "google": "Google Ads", **{k: v.name for k, v in SPECS.items()}}


def spec(platform: str) -> Spec:
    try:
        return SPECS[platform]
    except KeyError:
        raise ProviderError(f"Unknown platform {platform!r}") from None


def app_keys(provider: str) -> tuple[str, str]:
    """(client id, client secret) of our app at a sign-in provider."""
    s = get_settings()
    return {
        "google": (s.google_client_id, s.google_client_secret),
        "amazon": (s.amazon_client_id, s.amazon_client_secret),
        "microsoft": (s.microsoft_ads_client_id, s.microsoft_ads_client_secret),
        "linkedin": (s.linkedin_ads_client_id, s.linkedin_ads_client_secret),
        "snapchat": (s.snapchat_client_id, s.snapchat_client_secret),
        "pinterest": (s.pinterest_app_id, s.pinterest_app_secret),
        "flipkart": (s.flipkart_client_id, s.flipkart_client_secret),
        "adobe": (s.adobe_client_id, s.adobe_client_secret),
        "x": (s.x_consumer_key, s.x_consumer_secret),
    }.get(provider, ("", ""))


def configured(platform: str) -> tuple[bool, str]:
    """Can this server connect the platform? (False, why) when its app keys are missing."""
    sp = spec(platform)
    if sp.provider in FORM_PROVIDERS:
        return True, ""
    cid, secret = app_keys(sp.provider)
    missing = not (cid and secret) or (sp.provider == "microsoft" and not get_settings().microsoft_ads_developer_token)
    return (False, f"{sp.name} isn't set up on this server yet.") if missing else (True, "")
