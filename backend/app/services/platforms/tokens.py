"""A valid token for a stored connection (renewed shortly before it runs out), the headers every connector call
carries, and listing the accounts a login can see."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.middleware import utcnow
from app.core.security import decrypt, encrypt
from app.db.models import Connection
from app.services.connections import ProviderError
from app.services.platforms import signin
from app.services.platforms.registry import spec

RENEW_BEFORE = timedelta(seconds=120)


def _fresh(conn: Connection) -> bool:
    return conn.token_expires_at is None or conn.token_expires_at - utcnow() > RENEW_BEFORE


def renewable(conn: Connection) -> bool:
    """A login the platform renews for us: an OAuth sign-in with a refresh token, or a store's app keys."""
    return spec(conn.platform).provider not in ("token", "x") and bool(conn.refresh_token_enc)


async def access_token(db: AsyncSession, conn: Connection, *, force: bool = False) -> str:
    """A valid access token for the connection, renewed (and saved) when it's about to run out or `force`.
    Raises ProviderError(reconnect=True) when it can't be renewed."""
    if not force and _fresh(conn):
        return decrypt(conn.access_token_enc)
    if not conn.refresh_token_enc:
        raise ProviderError(f"{spec(conn.platform).name} access ran out", reconnect=True)
    tok = await signin.renew(conn.platform, decrypt(conn.refresh_token_enc))
    conn.access_token_enc = encrypt(tok["access_token"])
    if tok.get("refresh_token"):  # some providers replace the refresh token each time
        conn.refresh_token_enc = encrypt(tok["refresh_token"])
    conn.token_expires_at = signin.expiry(tok.get("expires_in"))
    conn.status, conn.last_error, conn.updated_at = "active", None, utcnow()
    await db.flush()
    return tok["access_token"]


def headers(platform: str, token: str, *, allowed: list[str] | None = None, write: bool = False) -> dict[str, str]:
    """What a connector needs on every call (backend/tools/connectors/kit): our key, the person's token, the
    accounts they enabled (the connector refuses every other one) and the platform's extras."""
    s = get_settings()
    sp = spec(platform)
    h = {"X-Internal-Key": s.connectors_key, **{k: v for k, v in sp.extra(s).items() if v}}
    if sp.provider == "x":  # OAuth 1.0a: the connector signs with the token and its secret
        token, _, secret = token.partition(":")
        h["X-Platform-Token-Secret"] = secret
    h["X-Platform-Token"] = token
    if allowed is not None:
        h["X-Allowed-Accounts"] = ",".join(sorted(allowed)) or "-"
    if write:
        h["X-Platform-Write"] = "1"
    return h


def account_row(a: dict[str, Any]) -> dict[str, Any]:
    """One listed account as stored in the connection's metadata: what the connector sent, id as text."""
    business = a.get("business") or a.get("region") or a.get("type") or a.get("account_type")
    return {
        **{k: v for k, v in a.items() if isinstance(v, (str, int, float, bool)) or v is None},
        "id": str(a.get("id")),
        "name": a.get("name") or a.get("display_name") or a.get("title") or str(a.get("id")),
        "business": str(business) if business is not None else None,
    }


async def list_accounts(platform: str, token: str) -> list[dict[str, Any]]:
    """The accounts this login can see, from the platform's connector."""
    from app.mcp import connectors_client  # the MCP package imports this module

    sp = spec(platform)
    out = await connectors_client.call(platform, sp.list_tool, {}, headers(platform, token))
    if out.error:
        raise ProviderError(f"Connected, but {sp.name} didn't list your {sp.account_word}s: {out.error}", out.reconnect)
    rows = (out.data or {}).get(sp.list_key) or []
    return [account_row(a) for a in rows if isinstance(a, dict) and a.get("id") is not None]
