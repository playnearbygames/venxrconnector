"""Email + password accounts: sign-up, log-in, password reset and email verification links.

Reset and verify links are single-use, stored as sha256, expire (1 hour / 3 days), and only the newest link of
each kind works. A link is also void once the account's email changes.
"""

from __future__ import annotations

import logging
import re
import uuid
from datetime import timedelta
from typing import Literal

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import AppError, Conflict, Forbidden, Gone, Unauthorized
from app.core.middleware import utcnow
from app.core.security import hash_password, random_token, sha256_hex, verify_password
from app.db.models import EmailToken, User
from app.services import sessions
from app.services.email import send_email

log = logging.getLogger("venxr.auth")

Purpose = Literal["reset", "verify"]
TOKEN_TTL: dict[str, timedelta] = {"reset": timedelta(hours=1), "verify": timedelta(days=3)}
EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")

# Run against a throwaway hash when the email is unknown, so a login takes the same time either way.
_DUMMY_HASH = hash_password(random_token(16))


def normalise_email(email: str) -> str:
    return email.strip().lower()


def suspended_message() -> str:
    return f"This account is suspended. Contact {get_settings().support_email} for help."


async def find_user_by_email(db: AsyncSession, email: str) -> User | None:
    return (await db.execute(select(User).where(User.email == normalise_email(email)))).scalar_one_or_none()


# ---------------- Sign-up and log-in ----------------


async def signup(db: AsyncSession, email: str, password: str) -> User:
    """Creates a password account and sends the confirmation email. Raises Conflict if the email is taken."""
    email = normalise_email(email)
    if not EMAIL_RE.match(email):
        raise AppError("Enter a valid email address.", code="invalid_email")
    existing = await find_user_by_email(db, email)
    if existing is not None:
        hint = (
            "Log in instead."
            if existing.password_hash
            else "It was created with Google, GitHub or another provider: use that button, or reset your password "
            "to add one."
        )
        raise Conflict(f"An account with that email already exists. {hint}", code="account_exists")
    user = User(email=email, password_hash=hash_password(password))
    db.add(user)
    await db.flush()
    await db.refresh(user)
    await send_verification_email_safely(db, user)
    return user


async def login(db: AsyncSession, email: str, password: str) -> User:
    """Checks email + password. Raises with the message to show on the login form."""
    user = await find_user_by_email(db, email)
    if user is not None and not user.password_hash:
        raise AppError(
            "This account signs in with Google, GitHub or another provider. Use that button, or choose "
            "“Forgot password?” to add a password.",
            code="social_only",
        )
    ok = verify_password(password, user.password_hash if user else _DUMMY_HASH)
    if user is None or not ok:
        raise Unauthorized("Wrong email or password.", code="wrong_credentials")
    if user.suspended_at is not None:
        raise Forbidden(suspended_message(), code="suspended")
    return user


async def start_session(db: AsyncSession, user_id: uuid.UUID, old_raw: str | None = None) -> str:
    """New session for the user; the browser's previous session (if any) is dropped (session rotation)."""
    if old_raw and len(old_raw) < 200:
        await sessions.delete_session(db, old_raw)
    return await sessions.create_session(db, user_id)


async def set_password(db: AsyncSession, user_id: uuid.UUID, password: str) -> None:
    await db.execute(update(User).where(User.id == user_id).values(password_hash=hash_password(password)))


# ---------------- Email links ----------------


async def create_email_token(db: AsyncSession, user: User, purpose: Purpose) -> str:
    """Issues a new link token; earlier unused links of the same kind stop working."""
    now = utcnow()
    await db.execute(
        update(EmailToken)
        .where(EmailToken.user_id == user.id, EmailToken.purpose == purpose, EmailToken.used_at.is_(None))
        .values(used_at=now)
    )
    raw = random_token(32)
    db.add(
        EmailToken(
            token_hash=sha256_hex(raw),
            user_id=user.id,
            purpose=purpose,
            email=user.email,
            expires_at=now + TOKEN_TTL[purpose],
        )
    )
    await db.flush()
    return raw


def _token_filter(raw: str, purpose: Purpose) -> list:
    return [
        EmailToken.token_hash == sha256_hex(raw),
        EmailToken.purpose == purpose,
        EmailToken.used_at.is_(None),
        EmailToken.expires_at > utcnow(),
        User.id == EmailToken.user_id,
        func.lower(User.email) == func.lower(EmailToken.email),
    ]


async def peek_email_token(db: AsyncSession, raw: str, purpose: Purpose) -> tuple[uuid.UUID, str] | None:
    """Validates a link without using it up (to show the reset form)."""
    row = (await db.execute(select(EmailToken.user_id, EmailToken.email).where(*_token_filter(raw, purpose)))).first()
    return (row[0], row[1]) if row else None


async def consume_email_token(db: AsyncSession, raw: str, purpose: Purpose) -> tuple[uuid.UUID, str] | None:
    """Uses up a link atomically. Returns (user_id, email), or None if it's invalid, used or expired."""
    stmt = (
        update(EmailToken)
        .where(*_token_filter(raw, purpose))
        .values(used_at=utcnow())
        .returning(EmailToken.user_id, EmailToken.email)
        .execution_options(synchronize_session=False)
    )
    row = (await db.execute(stmt)).first()
    return (row[0], row[1]) if row else None


async def prepare_reset_email(db: AsyncSession, user: User) -> tuple[str, str, list[str], tuple[str, str]]:
    """Creates a reset link. Returns the email to send (to, subject, lines, button), so it can be sent later."""
    s = get_settings()
    raw = await create_email_token(db, user, "reset")
    return (
        user.email,
        f"Reset your {s.company_name} password",
        [
            "We received a request to reset the password for your account.",
            "The link works once and expires in 1 hour. If you didn’t ask for this, you can ignore this email; "
            "your password won’t change.",
        ],
        ("Choose a new password", f"{s.base_url}/reset?token={raw}"),
    )


async def send_verification_email(db: AsyncSession, user: User) -> None:
    s = get_settings()
    raw = await create_email_token(db, user, "verify")
    await send_email(
        user.email,
        f"Confirm your email for {s.company_name}",
        [
            "Confirm this is your email address so we can send you billing and security notices.",
            "The link expires in 3 days.",
        ],
        ("Confirm email", f"{s.base_url}/verify?token={raw}"),
    )


async def send_verification_email_safely(db: AsyncSession, user: User) -> None:
    """Like send_verification_email, but a failed send never breaks the surrounding flow."""
    try:
        await send_verification_email(db, user)
    except Exception as e:  # noqa: BLE001 - email trouble must not block sign-up
        log.warning("verification email failed: %s", type(e).__name__)


async def reset_password(db: AsyncSession, raw: str, password: str) -> User:
    """Consumes a reset link, sets the password, confirms the email and signs out every session."""
    found = await consume_email_token(db, raw, "reset")
    if found is None:
        raise Gone("That link has expired. Request a new one.", code="link_expired")
    user_id = found[0]
    # A reset proves the inbox, so it also confirms the email.
    await db.execute(
        update(User)
        .where(User.id == user_id)
        .values(
            password_hash=hash_password(password), email_verified_at=func.coalesce(User.email_verified_at, func.now())
        )
    )
    await sessions.delete_user_sessions(db, user_id)
    user = (
        await db.execute(select(User).where(User.id == user_id).execution_options(populate_existing=True))
    ).scalar_one()
    if user.suspended_at is not None:
        raise Forbidden(suspended_message(), code="suspended")
    return user


async def verify_email(db: AsyncSession, raw: str) -> None:
    found = await consume_email_token(db, raw, "verify")
    if found is None:
        raise Gone(
            "This link has expired. Confirmation links expire after 3 days. Log in to get a new one.",
            code="link_expired",
        )
    await db.execute(
        update(User)
        .where(User.id == found[0])
        .values(email_verified_at=func.coalesce(User.email_verified_at, func.now()))
    )
    sessions.forget_user(found[0])
