"""Sign-in with Google, GitHub, Microsoft, Facebook and LinkedIn (OAuth 2.0 / OpenID Connect).

Linking rules (to stop account takeover through a social login):
  - a known identity (provider + provider user id) always signs in to its own user;
  - a new identity whose email the provider marks as VERIFIED is linked to the existing account with that email;
  - an unverified provider email never takes over an existing account: the user must log in and link it from
    Account settings instead. Microsoft doesn't say whether an address is verified, so it never auto-links.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import secrets
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from typing import Any, Literal
from urllib.parse import quote, urlencode

import httpx
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import decrypt, encrypt, random_token
from app.db.models import AuthIdentity, User
from app.services.auth import send_verification_email_safely

log = logging.getLogger("venxr.social")

ProviderId = Literal["google", "github", "microsoft", "facebook", "linkedin"]
PROVIDER_ORDER: tuple[ProviderId, ...] = ("google", "github", "microsoft", "facebook", "linkedin")
Mode = Literal["login", "link"]
_TIMEOUT = httpx.Timeout(15.0, connect=5.0)


class SignInError(Exception):
    """A sign-in problem the user can act on; the message is shown as-is."""

    def __init__(self, message: str, code: str = "sign_in_failed") -> None:
        super().__init__(message)
        self.message = message
        self.code = code


@dataclass
class Profile:
    id: str
    email: str | None
    email_verified: bool
    name: str | None
    avatar: str | None


@dataclass
class Provider:
    id: ProviderId
    label: str
    authorize_url: Callable[[], str]
    token_url: Callable[[], str]
    scope: str
    pkce: bool
    profile: Callable[[str], Awaitable[Profile]]
    extra_auth: dict[str, str] = field(default_factory=dict)


# ---------------- Provider profile fetchers ----------------


async def _get_json(url: str, token: str, accept: str = "application/json") -> Any:
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        res = await client.get(
            url, headers={"authorization": f"Bearer {token}", "accept": accept, "user-agent": "venxr-auth"}
        )
    if res.status_code >= 400:
        raise RuntimeError(f"{httpx.URL(url).host} returned {res.status_code}")
    return res.json()


def _meta_version() -> str:
    return get_settings().meta_api_version or "v26.0"


async def _google_profile(t: str) -> Profile:
    u = await _get_json("https://openidconnect.googleapis.com/v1/userinfo", t)
    return Profile(str(u["sub"]), u.get("email"), u.get("email_verified") is True, u.get("name"), u.get("picture"))


async def _github_profile(t: str) -> Profile:
    accept = "application/vnd.github+json"
    u = await _get_json("https://api.github.com/user", t, accept)
    try:
        emails = await _get_json("https://api.github.com/user/emails", t, accept)
    except (RuntimeError, httpx.HTTPError, ValueError):
        emails = []
    emails = emails if isinstance(emails, list) else []
    primary = next((e for e in emails if e.get("primary") and e.get("verified")), None) or next(
        (e for e in emails if e.get("verified")), None
    )
    return Profile(
        str(u["id"]),
        primary["email"] if primary else None,
        primary is not None,
        u.get("name") or u.get("login"),
        u.get("avatar_url"),
    )


async def _microsoft_profile(t: str) -> Profile:
    u = await _get_json("https://graph.microsoft.com/oidc/userinfo", t)
    email = u.get("email")
    if not email:
        try:
            me = await _get_json("https://graph.microsoft.com/v1.0/me?$select=mail,userPrincipalName", t)
        except (RuntimeError, httpx.HTTPError, ValueError):
            me = {}
        upn = me.get("userPrincipalName") or ""
        email = me.get("mail") or (upn if "@" in upn else None)
    # Microsoft doesn't say whether the address was verified, so it never auto-links to an existing account.
    return Profile(str(u["sub"]), email, False, u.get("name"), None)


async def _facebook_profile(t: str) -> Profile:
    u = await _get_json(f"https://graph.facebook.com/{_meta_version()}/me?fields=id,name,email,picture.type(large)", t)
    # Facebook only returns confirmed email addresses.
    picture = ((u.get("picture") or {}).get("data") or {}).get("url")
    return Profile(str(u["id"]), u.get("email"), bool(u.get("email")), u.get("name"), picture)


async def _linkedin_profile(t: str) -> Profile:
    u = await _get_json("https://api.linkedin.com/v2/userinfo", t)
    return Profile(str(u["sub"]), u.get("email"), u.get("email_verified") is True, u.get("name"), u.get("picture"))


def _ms_tenant() -> str:
    return quote(get_settings().microsoft_tenant or "common", safe="")


PROVIDERS: dict[ProviderId, Provider] = {
    "google": Provider(
        "google",
        "Google",
        lambda: "https://accounts.google.com/o/oauth2/v2/auth",
        lambda: "https://oauth2.googleapis.com/token",
        "openid email profile",
        True,
        _google_profile,
        {"prompt": "select_account"},
    ),
    "github": Provider(
        "github",
        "GitHub",
        lambda: "https://github.com/login/oauth/authorize",
        lambda: "https://github.com/login/oauth/access_token",
        "read:user user:email",
        False,
        _github_profile,
        {"allow_signup": "true"},
    ),
    "microsoft": Provider(
        "microsoft",
        "Microsoft",
        lambda: f"https://login.microsoftonline.com/{_ms_tenant()}/oauth2/v2.0/authorize",
        lambda: f"https://login.microsoftonline.com/{_ms_tenant()}/oauth2/v2.0/token",
        "openid email profile User.Read",
        True,
        _microsoft_profile,
        {"prompt": "select_account"},
    ),
    "facebook": Provider(
        "facebook",
        "Facebook",
        lambda: f"https://www.facebook.com/{_meta_version()}/dialog/oauth",
        lambda: f"https://graph.facebook.com/{_meta_version()}/oauth/access_token",
        "email,public_profile",
        False,
        _facebook_profile,
    ),
    "linkedin": Provider(
        "linkedin",
        "LinkedIn",
        lambda: "https://www.linkedin.com/oauth/v2/authorization",
        lambda: "https://www.linkedin.com/oauth/v2/accessToken",
        "openid profile email",
        False,
        _linkedin_profile,
    ),
}


def credentials(provider: ProviderId) -> tuple[str, str]:
    """(client id, secret). Google and Facebook reuse the ads apps' credentials unless login apps are set."""
    s = get_settings()
    return {
        "google": (
            s.google_login_client_id or s.google_client_id,
            s.google_login_client_secret or s.google_client_secret,
        ),
        "github": (s.github_client_id, s.github_client_secret),
        "microsoft": (s.microsoft_client_id, s.microsoft_client_secret),
        "facebook": (s.facebook_login_app_id or s.meta_app_id, s.facebook_login_app_secret or s.meta_app_secret),
        "linkedin": (s.linkedin_client_id, s.linkedin_client_secret),
    }[provider]


def is_provider(value: object) -> bool:
    return isinstance(value, str) and value in PROVIDERS


def provider_enabled(provider: str) -> bool:
    if not is_provider(provider):
        return False
    cid, secret = credentials(provider)  # type: ignore[arg-type]
    return bool(cid and secret)


def enabled_providers() -> list[dict[str, str]]:
    """Providers shown on the login page, in display order: [{id, label}]."""
    return [{"id": p, "label": PROVIDERS[p].label} for p in PROVIDER_ORDER if provider_enabled(p)]


def label(provider: str) -> str:
    return PROVIDERS[provider].label if is_provider(provider) else provider  # type: ignore[index]


def redirect_uri(provider: ProviderId) -> str:
    return f"{get_settings().base_url}/auth/{provider}/callback"


# ---------------- OAuth flow ----------------


@dataclass
class FlowState:
    state: str
    verifier: str | None
    provider: ProviderId
    next: str
    mode: Mode

    def seal(self) -> str:
        """Encrypted (AES-GCM) cookie value: confidential (PKCE verifier) and tamper-proof; base64url so it needs
        no cookie quoting."""
        return base64.urlsafe_b64encode(encrypt(json.dumps(asdict(self))).encode()).decode().rstrip("=")

    @classmethod
    def unseal(cls, value: str | None) -> FlowState | None:
        if not value or len(value) > 2000:
            return None
        try:
            sealed = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)).decode()
            data = json.loads(decrypt(sealed))
            return cls(
                str(data["state"]),
                data.get("verifier"),
                data["provider"],
                str(data["next"]),
                "link" if data.get("mode") == "link" else "login",
            )
        except Exception:  # noqa: BLE001 - any malformed cookie is simply "no flow"
            return None


def begin_flow(provider: ProviderId, next_path: str, mode: Mode) -> tuple[str, FlowState]:
    """The provider's sign-in URL and the state to keep in a short-lived cookie."""
    spec = PROVIDERS[provider]
    state = random_token(24)
    verifier = secrets.token_urlsafe(32) if spec.pkce else None
    params = {
        "client_id": credentials(provider)[0],
        "redirect_uri": redirect_uri(provider),
        "response_type": "code",
        "scope": spec.scope,
        "state": state,
    }
    if verifier:
        digest = hashlib.sha256(verifier.encode()).digest()
        params["code_challenge"] = base64.urlsafe_b64encode(digest).decode().rstrip("=")
        params["code_challenge_method"] = "S256"
    params.update(spec.extra_auth)
    return f"{spec.authorize_url()}?{urlencode(params)}", FlowState(state, verifier, provider, next_path, mode)


async def finish_flow(flow: FlowState, code: str) -> Profile:
    """Exchanges the code and fetches the user's profile."""
    spec = PROVIDERS[flow.provider]
    cid, secret = credentials(flow.provider)
    body = {
        "client_id": cid,
        "client_secret": secret,
        "code": code,
        "redirect_uri": redirect_uri(flow.provider),
        "grant_type": "authorization_code",
    }
    if flow.verifier:
        body["code_verifier"] = flow.verifier
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        res = await client.post(spec.token_url(), data=body, headers={"accept": "application/json"})
    try:
        data = res.json()
    except ValueError:
        data = {}
    token = data.get("access_token") if isinstance(data, dict) else None
    if res.status_code >= 400 or not token:
        raise RuntimeError(f"{spec.label} token exchange failed ({res.status_code})")
    return await spec.profile(token)


# ---------------- Users and identities ----------------


async def _identity_owner(db: AsyncSession, provider: str, provider_user_id: str) -> uuid.UUID | None:
    return (
        await db.execute(
            select(AuthIdentity.user_id).where(
                AuthIdentity.provider == provider, AuthIdentity.provider_user_id == provider_user_id
            )
        )
    ).scalar_one_or_none()


async def _has_other_identity(db: AsyncSession, user_id: uuid.UUID, provider: str, provider_user_id: str) -> bool:
    row = await db.execute(
        select(AuthIdentity.id).where(
            AuthIdentity.user_id == user_id,
            AuthIdentity.provider == provider,
            AuthIdentity.provider_user_id != provider_user_id,
        )
    )
    return row.first() is not None


async def _upsert_identity(db: AsyncSession, user_id: uuid.UUID, provider: str, p: Profile) -> None:
    stmt = insert(AuthIdentity).values(
        user_id=user_id, provider=provider, provider_user_id=p.id, email=p.email, last_login_at=func.now()
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[AuthIdentity.provider, AuthIdentity.provider_user_id],
        set_={"last_login_at": func.now(), "email": func.coalesce(stmt.excluded.email, AuthIdentity.email)},
    )
    await db.execute(stmt)


async def _fill_profile(db: AsyncSession, user: User, p: Profile) -> None:
    """Copies name/avatar and the verified flag the first time we learn them."""
    verified = p.email_verified and (p.email or "").lower() == user.email.lower()
    values: dict[str, Any] = {
        "name": func.coalesce(User.name, p.name),
        "avatar_url": func.coalesce(User.avatar_url, p.avatar),
    }
    if verified:
        values["email_verified_at"] = func.coalesce(User.email_verified_at, func.now())
    await db.execute(update(User).where(User.id == user.id).values(**values))
    await db.refresh(user)


async def resolve_social_user(
    db: AsyncSession, provider: ProviderId, p: Profile, mode: Mode, current: User | None
) -> tuple[User, bool, bool]:
    """Turns a provider profile into a venxr user following the linking rules. Returns (user, created, linked).
    In link mode, attaches the identity to `current` instead."""
    name = PROVIDERS[provider].label
    owner = await _identity_owner(db, provider, p.id)

    if mode == "link":
        if current is None:
            raise SignInError("Log in first, then connect this sign-in method.")
        if owner is not None and owner != current.id:
            raise SignInError(f"That {name} account is already used by another venxr account.")
        if await _has_other_identity(db, current.id, provider, p.id):
            raise SignInError(f"Your account already has a different {name} login. Remove it first.")
        await _upsert_identity(db, current.id, provider, p)
        return current, False, True

    if owner is not None:
        user = await db.get(User, owner)
        if user is None:
            raise SignInError("That account no longer exists.")
        await db.execute(
            update(AuthIdentity)
            .where(AuthIdentity.provider == provider, AuthIdentity.provider_user_id == p.id)
            .values(last_login_at=func.now(), email=func.coalesce(p.email, AuthIdentity.email))
        )
        await _fill_profile(db, user, p)
        return user, False, False

    if not p.email:
        raise SignInError(
            f"{name} didn't share an email address with us. Sign up with email instead, or allow "
            f"email access in {name}."
        )
    email = p.email.strip().lower()
    existing = (await db.execute(select(User).where(User.email == email))).scalar_one_or_none()
    if existing is not None:
        if not p.email_verified:
            raise SignInError(
                f"An account with {email} already exists. Log in with your password, then connect "
                f"{name} under Account settings."
            )
        if await _has_other_identity(db, existing.id, provider, p.id):
            raise SignInError(
                f"Your account already has a different {name} login. Log in with that one, or "
                f"remove it under Account settings first."
            )
        await _upsert_identity(db, existing.id, provider, p)
        await _fill_profile(db, existing, p)
        return existing, False, True

    user = User(email=email, password_hash=None, name=p.name, avatar_url=p.avatar)
    if p.email_verified:
        user.email_verified_at = func.now()  # type: ignore[assignment]
    db.add(user)
    await db.flush()
    await db.refresh(user)
    await _upsert_identity(db, user.id, provider, p)
    if not p.email_verified:
        await send_verification_email_safely(db, user)
    return user, True, False


async def identities_for(db: AsyncSession, user_id: uuid.UUID) -> list[AuthIdentity]:
    return list(
        (
            await db.execute(
                select(AuthIdentity).where(AuthIdentity.user_id == user_id).order_by(AuthIdentity.created_at)
            )
        )
        .scalars()
        .all()
    )


async def unlink_identity(db: AsyncSession, user: User, provider: str) -> None:
    """Removes a social login, refusing if it is the account's only way to sign in."""
    ids = await identities_for(db, user.id)
    if not any(i.provider == provider for i in ids):
        raise SignInError("That sign-in method is not connected.", "not_connected")
    if not user.password_hash and len(ids) <= 1:
        raise SignInError(
            "This is your only way to sign in. Set a password or connect another method first.", "last_sign_in_method"
        )
    await db.execute(delete(AuthIdentity).where(AuthIdentity.user_id == user.id, AuthIdentity.provider == provider))
