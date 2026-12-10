"""The sign-in flows: OAuth 2 consent and token exchange or renewal, X's OAuth 1.0a, and Shopify's store app
keys. Every platform that signs in on its own page sends the person back to one address, SIGN_IN."""

from __future__ import annotations

import base64
import hashlib
import re
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import httpx

from app.core.config import get_settings
from app.core.middleware import utcnow
from app.services.connections import ProviderError
from app.services.platforms import oauth1
from app.services.platforms.registry import OAUTH2, app_keys, spec

SIGN_IN = "/oauth/callback"  # register {BASE_URL}/oauth/callback with every provider


def redirect_uri() -> str:
    return f"{get_settings().base_url}{SIGN_IN}"


def _urls(provider: str) -> tuple[str, str]:
    """(consent page, token endpoint) of an OAuth 2 provider."""
    s = get_settings()
    return {
        "google": (s.google_auth_url, s.google_token_url),
        "amazon": (s.amazon_auth_url, s.amazon_token_url),
        "microsoft": (s.microsoft_auth_url, s.microsoft_token_url),
        "linkedin": (s.linkedin_auth_url, s.linkedin_token_url),
        "snapchat": (s.snapchat_auth_url, s.snapchat_token_url),
        "pinterest": (s.pinterest_auth_url, s.pinterest_token_url),
        "flipkart": (s.flipkart_auth_url, s.flipkart_token_url),
        "adobe": (s.adobe_auth_url, s.adobe_token_url),
    }[provider]


# ----------------------------------------------------------------------------- HTTP

_http: httpx.AsyncClient | None = None


def http() -> httpx.AsyncClient:
    global _http
    if _http is None or _http.is_closed:
        _http = httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=10.0))
    return _http


async def close_http() -> None:
    global _http
    if _http is not None:
        await _http.aclose()
    _http = None


# ----------------------------------------------------------------------------- OAuth 2


def consent_url(platform: str, state: str, verifier: str) -> str:
    """The platform's consent page. PKCE where the provider supports it (Google, Microsoft)."""
    sp = spec(platform)
    if sp.provider not in OAUTH2:
        raise ProviderError(f"{sp.name} connects from its form on the dashboard, not a sign-in page.")
    cid, _ = app_keys(sp.provider)
    auth_url, _ = _urls(sp.provider)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    q: dict[str, str] = {
        "client_id": cid,
        "redirect_uri": redirect_uri(),
        "response_type": "code",
        "state": state,
        "scope": ("," if sp.provider in ("pinterest", "adobe") else " ").join(sp.scopes),
    }
    if sp.provider == "google":
        q.update(
            access_type="offline",
            prompt="consent",
            include_granted_scopes="false",
            code_challenge=challenge,
            code_challenge_method="S256",
        )
    elif sp.provider == "microsoft":
        q.update(response_mode="query", prompt="select_account", code_challenge=challenge, code_challenge_method="S256")
    return f"{auth_url}?{urlencode(q)}"


async def _form_token(provider: str, data: dict[str, str]) -> dict[str, Any]:
    """An OAuth 2 token endpoint: client id and secret in the form body (Pinterest: HTTP Basic auth)."""
    _, url = _urls(provider)
    cid, secret = app_keys(provider)
    try:
        if provider == "pinterest":
            r = await http().post(url, data=data, auth=httpx.BasicAuth(cid, secret))
        else:
            r = await http().post(url, data={**data, "client_id": cid, "client_secret": secret})
    except httpx.HTTPError:
        raise ProviderError(f"Couldn't reach {provider.title()} just now. Try again.") from None
    try:
        body = r.json() if r.content else {}
    except ValueError:
        body = {}
    if r.status_code >= 400 or not isinstance(body, dict) or not body.get("access_token"):
        code = str(body.get("error") or "") if isinstance(body, dict) else ""
        said = (body.get("error_description") if isinstance(body, dict) else None) or code or f"HTTP {r.status_code}"
        raise ProviderError(
            f"{provider.title()} refused: {said}", reconnect=code in ("invalid_grant", "invalid_client")
        )
    return body


async def exchange(platform: str, code: str, verifier: str) -> dict[str, Any]:
    """{access_token, refresh_token?, expires_in?, scope?} for a consent code."""
    sp = spec(platform)
    data = {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri()}
    if sp.provider in ("google", "microsoft"):
        data["code_verifier"] = verifier
    if sp.provider in ("microsoft", "flipkart"):
        data["scope"] = " ".join(sp.scopes)
    return await _form_token(sp.provider, data)


async def renew(platform: str, refresh: str) -> dict[str, Any]:
    sp = spec(platform)
    if sp.provider == "shopify":  # no refresh token: the app's keys get the next 24-hour token
        return await store_token(*unpack_store(refresh))
    if not refresh or sp.provider not in OAUTH2:
        raise ProviderError(f"{sp.name} access ran out", reconnect=True)
    data = {"grant_type": "refresh_token", "refresh_token": refresh}
    if sp.provider == "microsoft":
        data["scope"] = " ".join(sp.scopes)
    return await _form_token(sp.provider, data)


def expiry(seconds: Any) -> datetime | None:
    try:
        return utcnow() + timedelta(seconds=int(seconds)) if seconds else None
    except (TypeError, ValueError):
        return None


# ----------------------------------------------------------------------------- X (OAuth 1.0a)


async def _x_post(path: str, *, token: str = "", token_secret: str = "", oauth: dict[str, str] | None = None) -> dict:
    url = f"{get_settings().x_oauth_base.rstrip('/')}{path}"
    key, secret = app_keys("x")
    auth = oauth1.header("POST", url, key, secret, token=token, token_secret=token_secret, extra_oauth=oauth)
    try:
        r = await http().post(url, headers={"Authorization": auth})
    except httpx.HTTPError:
        raise ProviderError("Couldn't reach X just now. Try again.") from None
    if r.status_code >= 400:
        raise ProviderError(f"X refused the sign-in (HTTP {r.status_code}).", reconnect=r.status_code == 401)
    return oauth1.parse(r.text)


async def x_request_token() -> tuple[str, str, str]:
    """(authorize URL, request token, request token secret): step 1 of X's sign-in."""
    body = await _x_post("/oauth/request_token", oauth={"oauth_callback": redirect_uri()})
    tok, sec = body.get("oauth_token", ""), body.get("oauth_token_secret", "")
    if not tok or str(body.get("oauth_callback_confirmed")) != "true":
        raise ProviderError("X didn't accept the callback URL. Add it to the app's callback URLs in the X console.")
    return f"{get_settings().x_oauth_base.rstrip('/')}/oauth/authorize?{urlencode({'oauth_token': tok})}", tok, sec


async def x_access_token(request_token: str, request_secret: str, verifier: str) -> dict[str, Any]:
    """Step 3: the person's access token, stored as "<token>:<secret>" (headers() splits it)."""
    body = await _x_post(
        "/oauth/access_token", token=request_token, token_secret=request_secret, oauth={"oauth_verifier": verifier}
    )
    tok, sec = body.get("oauth_token", ""), body.get("oauth_token_secret", "")
    if not tok or not sec:
        raise ProviderError("X didn't return access. Connect again.")
    return {"access_token": f"{tok}:{sec}", "who": f"@{body['screen_name']}" if body.get("screen_name") else ""}


# ----------------------------------------------------------------------------- Shopify (the merchant's own app)

_SHOP = re.compile(r"^[a-z0-9][a-z0-9-]{0,60}\.myshopify\.com$")
_SHOP_ADMIN = re.compile(r"^admin\.shopify\.com/store/([a-z0-9][a-z0-9-]{0,60})")


def clean_shop(raw: str) -> str:
    """A store's myshopify.com address from what a person pastes: the address, its admin URL or just the name.
    A token is only ever sent to a myshopify.com address."""
    v = re.sub(r"^https?://", "", str(raw or "").strip().lower()).strip("/")
    m = _SHOP_ADMIN.match(v)
    v = f"{m.group(1)}.myshopify.com" if m else v.split("/", 1)[0]
    if v and "." not in v:
        v += ".myshopify.com"
    if not _SHOP.match(v):
        raise ProviderError("Use the store's myshopify.com address, like your-store.myshopify.com.")
    return v


def pack_store(shop: str, client_id: str, secret: str) -> str:
    """What is kept (encrypted) in place of a refresh token: the store and its app's keys."""
    return "|".join((shop, client_id, secret))


def unpack_store(packed: str) -> tuple[str, str, str]:
    shop, client_id, secret = ([*packed.split("|", 2), "", ""])[:3]
    return shop, client_id, secret


async def store_token(shop: str, client_id: str, secret: str) -> dict[str, Any]:
    """A 24-hour Admin API token from the store app's keys (client credentials grant), handed on as
    "<store>|<token>": the connector needs both."""
    shop = clean_shop(shop)
    url = f"{get_settings().shopify_admin_url.format(shop=shop).rstrip('/')}/oauth/access_token"
    try:
        r = await http().post(
            url, data={"grant_type": "client_credentials", "client_id": client_id, "client_secret": secret}
        )
    except httpx.HTTPError:
        raise ProviderError("Couldn't reach Shopify just now. Try again.") from None
    try:
        body = r.json() if r.content else {}
    except ValueError:
        body = {}
    if r.status_code == 404:
        raise ProviderError(f"Shopify has no store at {shop}. Check the address.")
    if r.status_code >= 400 or not isinstance(body, dict) or not body.get("access_token"):
        raise ProviderError(
            "Shopify didn't accept the app's client ID and secret for this store. Check both, and that the app is "
            "installed on this store.",
            reconnect=True,
        )
    return {"access_token": f"{shop}|{body['access_token']}", "expires_in": body.get("expires_in") or 86399}
