"""Connecting a platform: the sign-in state kept between the redirect and the callback, and saving a new login
with the accounts it can see (checked before anything is stored)."""

from __future__ import annotations

import json
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import decrypt, encrypt, random_token
from app.services import connections
from app.services.connections import ProviderError
from app.services.platforms import signin, tokens
from app.services.platforms.registry import SPECS, spec

STATE_COOKIE = "oauth_connect"
STATE_MAX_AGE = 10 * 60


def new_state(platform: str, **extra: str) -> tuple[str, str, str]:
    """(state, PKCE verifier, the encrypted cookie that remembers them for the callback)."""
    state, verifier = random_token(24), random_token(48)
    cookie = encrypt(json.dumps({"p": platform, "s": state, "v": verifier, "t": int(time.time()), **extra}))
    return state, verifier, cookie


def read_state(cookie: str | None) -> dict[str, Any] | None:
    """What new_state stored, or None when the cookie is missing, tampered with or too old."""
    if not cookie:
        return None
    try:
        data = json.loads(decrypt(cookie))
    except Exception:  # noqa: BLE001 - any decrypt/parse failure means "no valid state"
        return None
    if not isinstance(data, dict) or int(time.time()) - int(data.get("t") or 0) > STATE_MAX_AGE:
        return None
    return data if data.get("p") in SPECS else None


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


async def save(
    db: AsyncSession,
    user_id: uuid.UUID,
    platform: str,
    tok: dict[str, Any],
    *,
    refresh_override: str | None = None,
    who: str | None = None,
) -> str:
    """Lists the accounts the new login can see, stores the connection and says what happened."""
    sp = spec(platform)
    access = tok["access_token"]
    accounts = await tokens.list_accounts(platform, access)
    first = accounts[0]["name"] if len(accounts) == 1 else None
    await connections.upsert_connection(
        db,
        user_id=user_id,
        platform=platform,  # type: ignore[arg-type]
        external_account_id=None,
        external_account_name=who or tok.get("who") or first,
        access_token=access,
        refresh_token=refresh_override or tok.get("refresh_token"),
        expires_at=signin.expiry(tok.get("expires_in")),
        scopes=str(tok.get("scope") or " ".join(sp.scopes)) or None,
        metadata={
            "ad_accounts": accounts,
            "accounts_synced_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        },
    )
    if accounts:
        return f"{sp.name} connected: {_plural(len(accounts), sp.account_word)} found"
    return f"{sp.name} connected, but this login can't see any {sp.account_word}s yet."


async def connect_with_token(db: AsyncSession, user_id: uuid.UUID, platform: str, token: str) -> str:
    """A pasted API token (The Trade Desk, AppsFlyer, Adjust, DoubleVerify, ChatGPT Ads, Ahrefs)."""
    sp = spec(platform)
    if sp.provider != "token":
        raise ProviderError(f"{sp.name} doesn't connect with a pasted token.")
    token = token.strip()
    if not token:
        raise ProviderError(f"Paste the {sp.token_label}.")
    return await save(db, user_id, platform, {"access_token": token})


async def connect_store(db: AsyncSession, user_id: uuid.UUID, shop: str, client_id: str, secret: str) -> str:
    """Shopify: the store's own app keys, traded for a 24-hour token that is renewed from them."""
    shop = signin.clean_shop(shop)
    client_id, secret = client_id.strip(), secret.strip()
    if not client_id or not secret:
        raise ProviderError("Paste the app's client ID and secret.")
    tok = await signin.store_token(shop, client_id, secret)
    return await save(
        db, user_id, "shopify", tok, refresh_override=signin.pack_store(shop, client_id, secret), who=shop
    )
