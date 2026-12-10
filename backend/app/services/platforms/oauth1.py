"""OAuth 1.0a (RFC 5849) for X: the Ads API accepts only user-context OAuth 1.0a, so sign-in is the three-legged
flow (request token -> X's authorize page -> access token) and every request is HMAC-SHA1 signed.

The X connector signs its own API calls; the backend only runs the sign-in here. X's access tokens don't expire (the
person can revoke them), so there is no refresh."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
from typing import Any
from urllib.parse import parse_qsl, quote, urlsplit


def _pct(s: str) -> str:
    return quote(str(s), safe="~-._")


def signature(method: str, url: str, params: dict[str, str], consumer_secret: str, token_secret: str = "") -> str:
    """The HMAC-SHA1 signature of a request (url without its query; params = query + body + oauth_* params)."""
    parts = urlsplit(url)
    base_url = f"{parts.scheme.lower()}://{parts.netloc.lower()}{parts.path}"
    pairs = sorted((_pct(k), _pct(v)) for k, v in params.items())
    norm = "&".join(f"{k}={v}" for k, v in pairs)
    base = "&".join((method.upper(), _pct(base_url), _pct(norm)))
    key = f"{_pct(consumer_secret)}&{_pct(token_secret)}"
    return base64.b64encode(hmac.new(key.encode(), base.encode(), hashlib.sha1).digest()).decode()


def header(
    method: str,
    url: str,
    consumer_key: str,
    consumer_secret: str,
    *,
    token: str = "",
    token_secret: str = "",
    extra_oauth: dict[str, str] | None = None,
    body: dict[str, str] | None = None,
    nonce: str | None = None,
    ts: str | None = None,
) -> str:
    """The Authorization header for one request."""
    oauth = {
        "oauth_consumer_key": consumer_key,
        "oauth_nonce": nonce or secrets.token_hex(16),
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": ts or str(int(time.time())),
        "oauth_version": "1.0",
        **(extra_oauth or {}),
    }
    if token:
        oauth["oauth_token"] = token
    query = dict(parse_qsl(urlsplit(url).query, keep_blank_values=True))
    oauth["oauth_signature"] = signature(method, url, {**query, **(body or {}), **oauth}, consumer_secret, token_secret)
    return "OAuth " + ", ".join(f'{_pct(k)}="{_pct(v)}"' for k, v in sorted(oauth.items()))


def parse(text: str) -> dict[str, Any]:
    return dict(parse_qsl(text or "", keep_blank_values=True))
