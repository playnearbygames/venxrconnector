"""MCP OAuth 2.1 authorization server (dynamic client registration + PKCE S256), so Claude, ChatGPT and other
clients can connect with a "Connect" button instead of a pasted private link.

    Client → POST /mcp (no token) → 401 + WWW-Authenticate: resource_metadata=…
           → /.well-known/oauth-protected-resource/mcp → /.well-known/oauth-authorization-server
           → POST /register → GET /authorize → frontend /oauth/consent?req=… (log in + approve) → redirect ?code=
           → POST /token (code + PKCE verifier) → access + refresh token → POST /mcp with Bearer vxa_…

The protocol endpoints are the MCP SDK's handlers (mcp.server.auth); this module is their storage provider over
the oauth_* tables. Codes and tokens are stored as sha256; client secrets as sha256 plus an encrypted copy.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from urllib.parse import urlparse

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyUrl, ValidationError
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import sessionmaker
from app.core.middleware import utcnow
from app.core.security import decrypt, encrypt, random_token, sha256_hex
from app.db.models import OAuthClient, OAuthCode, OAuthRequest, User
from app.db.models import OAuthToken as OAuthTokenRow

ACCESS_TTL = 3600
REFRESH_TTL = 90 * 24 * 3600
CODE_TTL = 300
REQUEST_TTL = 30 * 60
MCP_SCOPE = "ads"
ACCESS_PREFIX = "vxa_"
REFRESH_PREFIX = "vxr_rt_"
MAX_TOKEN_LEN = 200
_BLOCKED_SCHEMES = {"javascript", "data", "vbscript", "file", "blob", "about"}
_LOOPBACK = {"localhost", "127.0.0.1", "[::1]", "::1"}


def mcp_resource_url() -> str:
    return f"{get_settings().base_url}/mcp"


def resource_metadata_url() -> str:
    return f"{get_settings().base_url}/.well-known/oauth-protected-resource/mcp"


def _epoch(dt: Any) -> int:
    return int(dt.timestamp())


def _scopes(value: str | None) -> list[str]:
    return (value or MCP_SCOPE).split()


def _check_redirect_uri(uri: str) -> None:
    """Registered redirect URIs: https, http on loopback only (native/desktop apps), or an app's custom scheme.
    Script-capable schemes are refused because the consent page navigates to the URI."""
    if len(uri) > 2000:
        raise RegistrationError("invalid_redirect_uri", "redirect_uri is too long")
    parsed = urlparse(uri)
    scheme = parsed.scheme.lower()
    if not scheme or scheme in _BLOCKED_SCHEMES:
        raise RegistrationError("invalid_redirect_uri", f"redirect_uri scheme '{scheme}' is not allowed")
    if scheme == "http" and (parsed.hostname or "") not in _LOOPBACK:
        raise RegistrationError("invalid_redirect_uri", "http redirect URIs are allowed for localhost only")
    if parsed.fragment:
        raise RegistrationError("invalid_redirect_uri", "redirect_uri must not contain a fragment")


def _resource_ok(resource: str) -> bool:
    base = get_settings().base_url
    return resource.rstrip("/") in {base, mcp_resource_url()}


@dataclass
class AccessInfo:
    """What the MCP endpoint needs from a valid OAuth access token."""

    token_id: uuid.UUID
    user_id: uuid.UUID
    client_id: str
    client_name: str | None


class VenxrOAuthProvider:
    """OAuthAuthorizationServerProvider over the oauth_clients / oauth_requests / oauth_codes / oauth_tokens tables."""

    # ---------------- Clients ----------------

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        if not client_id or len(client_id) > MAX_TOKEN_LEN:
            return None
        async with sessionmaker()() as db:
            info = (
                await db.execute(select(OAuthClient.info).where(OAuthClient.client_id == client_id))
            ).scalar_one_or_none()
        if info is None:
            return None
        data = dict(info)
        enc = data.pop("client_secret_enc", None)
        if enc:
            data["client_secret"] = decrypt(enc)
        # Scopes don't gate anything here; make sure the standard one is always allowed.
        scopes = set((data.get("scope") or "").split()) | {MCP_SCOPE}
        data["scope"] = " ".join(sorted(scopes))
        data["client_id"] = client_id
        try:
            return OAuthClientInformationFull.model_validate(data)
        except ValidationError:
            return None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        if len(client_info.redirect_uris or []) > 10:
            raise RegistrationError("invalid_client_metadata", "Too many redirect_uris (max 10)")
        for uri in client_info.redirect_uris or []:
            _check_redirect_uri(str(uri))
        if client_info.client_name and len(client_info.client_name) > 200:
            raise RegistrationError("invalid_client_metadata", "client_name is too long (max 200)")
        stored = client_info.model_dump(mode="json", exclude_none=True)
        secret = stored.pop("client_secret", None)
        if secret:
            stored["client_secret_enc"] = encrypt(secret)
        async with sessionmaker()() as db:
            db.add(
                OAuthClient(
                    client_id=client_info.client_id,
                    client_secret_hash=sha256_hex(secret) if secret else None,
                    info=stored,
                )
            )
            await db.commit()

    # ---------------- Authorization ----------------

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        """Parks the request and sends the user to the frontend login + consent page."""
        if params.resource and not _resource_ok(params.resource):
            raise AuthorizeError("invalid_request", f"resource must be {mcp_resource_url()}")
        request_id = random_token(24)
        async with sessionmaker()() as db:
            await db.execute(delete(OAuthRequest).where(OAuthRequest.expires_at < utcnow()))
            db.add(
                OAuthRequest(
                    id=request_id,
                    client_id=client.client_id,
                    params={
                        "redirectUri": str(params.redirect_uri),
                        "redirectUriProvidedExplicitly": params.redirect_uri_provided_explicitly,
                        "state": params.state,
                        "scopes": params.scopes or [MCP_SCOPE],
                        "codeChallenge": params.code_challenge,
                        "resource": params.resource,
                    },
                    expires_at=utcnow() + timedelta(seconds=REQUEST_TTL),
                )
            )
            await db.commit()
        return f"{get_settings().base_url}/oauth/consent?req={request_id}"

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        if len(authorization_code) > MAX_TOKEN_LEN:
            return None
        async with sessionmaker()() as db:
            row = (
                await db.execute(
                    select(OAuthCode).where(
                        OAuthCode.code_hash == sha256_hex(authorization_code),
                        OAuthCode.client_id == client.client_id,
                        OAuthCode.used_at.is_(None),
                    )
                )
            ).scalar_one_or_none()
        if row is None:
            return None
        return AuthorizationCode(
            code=authorization_code,
            scopes=_scopes(row.scopes),
            expires_at=row.expires_at.timestamp(),
            client_id=row.client_id,
            code_challenge=row.code_challenge,
            redirect_uri=AnyUrl(row.redirect_uri),
            redirect_uri_provided_explicitly=True,
            resource=row.resource,
            subject=str(row.user_id),
        )

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        """Single use: the code is marked used in the same statement that reads it."""
        async with sessionmaker()() as db:
            row = (
                await db.execute(
                    update(OAuthCode)
                    .where(
                        OAuthCode.code_hash == sha256_hex(authorization_code.code),
                        OAuthCode.client_id == client.client_id,
                        OAuthCode.used_at.is_(None),
                        OAuthCode.expires_at > utcnow(),
                    )
                    .values(used_at=utcnow())
                    .returning(OAuthCode.user_id, OAuthCode.scopes, OAuthCode.resource)
                )
            ).first()
            if row is None:
                raise TokenError("invalid_grant", "Authorization code is invalid, expired or already used")
            tokens = await _issue_tokens(db, client.client_id, row.user_id, row.scopes or MCP_SCOPE, row.resource)
            await db.commit()
        return tokens

    # ---------------- Refresh and access tokens ----------------

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> RefreshToken | None:
        if not refresh_token.startswith(REFRESH_PREFIX) or len(refresh_token) > MAX_TOKEN_LEN:
            return None
        async with sessionmaker()() as db:
            row = (
                await db.execute(
                    select(OAuthTokenRow).where(
                        OAuthTokenRow.refresh_hash == sha256_hex(refresh_token),
                        OAuthTokenRow.client_id == client.client_id,
                        OAuthTokenRow.revoked_at.is_(None),
                        OAuthTokenRow.refresh_expires_at > utcnow(),
                    )
                )
            ).scalar_one_or_none()
        if row is None:
            return None
        return RefreshToken(
            token=refresh_token,
            client_id=row.client_id,
            scopes=_scopes(row.scopes),
            expires_at=_epoch(row.refresh_expires_at) if row.refresh_expires_at else None,
            subject=str(row.user_id),
        )

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]
    ) -> OAuthToken:
        """Rotation: the old pair stops working as soon as the new one is issued."""
        async with sessionmaker()() as db:
            row = (
                await db.execute(
                    update(OAuthTokenRow)
                    .where(
                        OAuthTokenRow.refresh_hash == sha256_hex(refresh_token.token),
                        OAuthTokenRow.client_id == client.client_id,
                        OAuthTokenRow.revoked_at.is_(None),
                        OAuthTokenRow.refresh_expires_at > utcnow(),
                    )
                    .values(revoked_at=utcnow())
                    .returning(OAuthTokenRow.user_id, OAuthTokenRow.scopes, OAuthTokenRow.resource)
                )
            ).first()
            if row is None:
                raise TokenError("invalid_grant", "Refresh token is invalid or expired")
            tokens = await _issue_tokens(
                db, client.client_id, row.user_id, " ".join(scopes) or row.scopes or MCP_SCOPE, row.resource
            )
            await db.commit()
        return tokens

    async def load_access_token(self, token: str) -> AccessToken | None:
        if not token.startswith(ACCESS_PREFIX) or len(token) > MAX_TOKEN_LEN:
            return None
        async with sessionmaker()() as db:
            row = (
                await db.execute(
                    select(OAuthTokenRow).where(
                        OAuthTokenRow.access_hash == sha256_hex(token),
                        OAuthTokenRow.revoked_at.is_(None),
                        OAuthTokenRow.access_expires_at > utcnow(),
                    )
                )
            ).scalar_one_or_none()
        if row is None:
            return None
        return AccessToken(
            token=token,
            client_id=row.client_id,
            scopes=_scopes(row.scopes),
            expires_at=_epoch(row.access_expires_at),
            resource=row.resource,
            subject=str(row.user_id),
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        h = sha256_hex(token.token)
        async with sessionmaker()() as db:
            await db.execute(
                update(OAuthTokenRow)
                .where(
                    OAuthTokenRow.client_id == token.client_id,
                    OAuthTokenRow.revoked_at.is_(None),
                    (OAuthTokenRow.access_hash == h) | (OAuthTokenRow.refresh_hash == h),
                )
                .values(revoked_at=utcnow())
            )
            await db.commit()


provider = VenxrOAuthProvider()


async def _issue_tokens(
    db: AsyncSession, client_id: str, user_id: uuid.UUID, scopes: str, resource: str | None
) -> OAuthToken:
    access = f"{ACCESS_PREFIX}{random_token(32)}"
    refresh = f"{REFRESH_PREFIX}{random_token(32)}"
    now = utcnow()
    db.add(
        OAuthTokenRow(
            client_id=client_id,
            user_id=user_id,
            access_hash=sha256_hex(access),
            refresh_hash=sha256_hex(refresh),
            scopes=scopes,
            resource=resource,
            access_expires_at=now + timedelta(seconds=ACCESS_TTL),
            refresh_expires_at=now + timedelta(seconds=REFRESH_TTL),
        )
    )
    await db.flush()
    return OAuthToken(
        access_token=access, token_type="Bearer", expires_in=ACCESS_TTL, refresh_token=refresh, scope=scopes
    )


# ---------------- MCP endpoint: bearer verification ----------------


async def verify_access_token(db: AsyncSession, token: str) -> tuple[AccessInfo, User] | None:
    """A live access token and its owner (suspended owners included; the caller decides)."""
    if not token.startswith(ACCESS_PREFIX) or len(token) > MAX_TOKEN_LEN:
        return None
    row = (
        await db.execute(
            select(OAuthTokenRow.id, OAuthTokenRow.client_id, OAuthClient.info["client_name"].astext, User)
            .join(OAuthClient, OAuthClient.client_id == OAuthTokenRow.client_id)
            .join(User, User.id == OAuthTokenRow.user_id)
            .where(
                OAuthTokenRow.access_hash == sha256_hex(token),
                OAuthTokenRow.revoked_at.is_(None),
                OAuthTokenRow.access_expires_at > utcnow(),
            )
        )
    ).first()
    if row is None:
        return None
    return AccessInfo(row[0], row[3].id, row[1], row[2]), row[3]


# ---------------- Consent (frontend page) ----------------


@dataclass
class PendingAuthorization:
    id: str
    client_id: str
    client_name: str
    redirect_uri: str
    state: str | None
    scopes: list[str]
    code_challenge: str
    resource: str | None

    @property
    def redirect_host(self) -> str:
        parsed = urlparse(self.redirect_uri)
        return parsed.netloc or parsed.scheme


async def load_pending(db: AsyncSession, request_id: str) -> PendingAuthorization | None:
    if not request_id or len(request_id) > MAX_TOKEN_LEN:
        return None
    row = (
        await db.execute(
            select(OAuthRequest, OAuthClient.info)
            .join(OAuthClient, OAuthClient.client_id == OAuthRequest.client_id)
            .where(OAuthRequest.id == request_id, OAuthRequest.expires_at > utcnow())
        )
    ).first()
    if row is None:
        return None
    req, info = row[0], row[1] or {}
    p = req.params or {}
    return PendingAuthorization(
        id=req.id,
        client_id=req.client_id,
        client_name=(info.get("client_name") or "An AI assistant")[:200],
        redirect_uri=p["redirectUri"],
        state=p.get("state"),
        scopes=p.get("scopes") or [MCP_SCOPE],
        code_challenge=p["codeChallenge"],
        resource=p.get("resource"),
    )


async def complete_authorization(db: AsyncSession, pending: PendingAuthorization, user: User, approved: bool) -> str:
    """The user approved or denied: the URL that finishes the OAuth redirect back to the client."""
    await db.execute(delete(OAuthRequest).where(OAuthRequest.id == pending.id))
    if not approved:
        return construct_redirect_uri(
            pending.redirect_uri, error="access_denied", error_description="The user denied access", state=pending.state
        )
    code = random_token(32)
    db.add(
        OAuthCode(
            code_hash=sha256_hex(code),
            client_id=pending.client_id,
            user_id=user.id,
            redirect_uri=pending.redirect_uri,
            code_challenge=pending.code_challenge,
            scopes=" ".join(pending.scopes),
            resource=pending.resource,
            expires_at=utcnow() + timedelta(seconds=CODE_TTL),
        )
    )
    await db.flush()
    return construct_redirect_uri(pending.redirect_uri, code=code, state=pending.state)


# ---------------- Connected apps (dashboard) ----------------


async def list_oauth_apps(db: AsyncSession, user_id: uuid.UUID) -> list[dict[str, Any]]:
    """Apps the user has connected over OAuth: [{clientId, clientName, createdAt, lastUsedAt}]."""
    name = OAuthClient.info["client_name"].astext
    rows = (
        await db.execute(
            select(
                OAuthTokenRow.client_id, name, func.min(OAuthTokenRow.created_at), func.max(OAuthTokenRow.last_used_at)
            )
            .join(OAuthClient, OAuthClient.client_id == OAuthTokenRow.client_id)
            .where(
                OAuthTokenRow.user_id == user_id,
                OAuthTokenRow.revoked_at.is_(None),
                OAuthTokenRow.refresh_expires_at > utcnow(),
            )
            .group_by(OAuthTokenRow.client_id, name)
            .order_by(func.max(OAuthTokenRow.created_at).desc())
        )
    ).all()
    return [{"clientId": r[0], "clientName": r[1], "createdAt": r[2], "lastUsedAt": r[3]} for r in rows]


async def revoke_oauth_app(db: AsyncSession, user_id: uuid.UUID, client_id: str) -> None:
    await db.execute(
        update(OAuthTokenRow)
        .where(
            OAuthTokenRow.user_id == user_id, OAuthTokenRow.client_id == client_id, OAuthTokenRow.revoked_at.is_(None)
        )
        .values(revoked_at=utcnow())
    )
