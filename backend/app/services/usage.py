"""Plan enforcement helpers (monthly quota, ad-account limit) and trace formatting (scrubbing, truncation)."""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import asdict, dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import fetch_one
from app.db.models import Connection
from app.services.plans import Plan

# ---------------- Monthly quota ----------------


# What billing counts, as SQL, for every query that shows or checks it (quota, dashboard, admin): billable calls
# since the start of this month (UTC). Which calls are billable is decided in app/metering/meter.py.
MONTH_START_SQL = "date_trunc('month', now() at time zone 'utc') at time zone 'utc'"
BILLED_THIS_MONTH_SQL = f"billable and created_at >= {MONTH_START_SQL}"


async def calls_this_month(db: AsyncSession, user_id: uuid.UUID) -> int:
    """Billable calls this month (UTC): the number the plan's quota and billing use. Which calls are billable is
    decided in app/metering/meter.py."""
    row = await fetch_one(
        db,
        """select count(*)::int as n from tool_calls
            where user_id = :uid and """
        + BILLED_THIS_MONTH_SQL,
        {"uid": user_id},
    )
    return row["n"] if row else 0


async def calls_this_month_on(db: AsyncSession, user_id: uuid.UUID, platform: str) -> int:
    """Billable calls this month on one platform (its share of `calls_this_month`)."""
    row = await fetch_one(
        db,
        "select count(*)::int as n from tool_calls where user_id = :uid and platform = :p and " + BILLED_THIS_MONTH_SQL,
        {"uid": user_id, "p": platform},
    )
    return row["n"] if row else 0


# ---------------- Ad-account limit ----------------

_ACCOUNT_ARG_KEYS = ("ad_account_id", "account_id", "customer_id", "ad_account_ids", "account_ids", "customer_ids")
# The names the other platforms' connectors take an account (or several) under (Vajra v3 ACCOUNT_ARGS).
_CONNECTOR_ACCOUNT_KEYS = (
    "account_id",
    "account_ids",
    "accounts",
    "advertiser_id",
    "advertiser_ids",
    "profile_id",
    "profile_ids",
    "property_id",
    "customer_id",
    "app_id",
    "app_ids",
    "store",
    "ad_account_id",
    "site_url",
    "report_suite_id",
)
DIGIT_PLATFORMS = ("meta", "google")  # account ids compared as digits only ("act_123", "123-456-7890")


def normalise_account_id(value: Any) -> str:
    """ "act_123", "123", "123-456-7890" → digits only, so Meta and Google IDs compare cleanly."""
    return re.sub(r"\D", "", re.sub(r"^act_", "", str(value if value is not None else ""), flags=re.I))


def account_key(platform: str, value: Any) -> str:
    """An account id as stored and compared: digits for Meta and Google, the id as given elsewhere (GA4 property
    names, Shopify stores and Adobe report suites aren't numbers)."""
    if platform in DIGIT_PLATFORMS:
        return normalise_account_id(value)
    return str(value if value is not None else "").strip()


def accounts_in_args(args: dict[str, Any], platform: str = "meta") -> list[str]:
    """Accounts a tool call names in its arguments (top level, where every toolkit puts them)."""
    out: list[str] = []
    keys = _ACCOUNT_ARG_KEYS if platform in DIGIT_PLATFORMS else _CONNECTOR_ACCOUNT_KEYS
    for key in keys:
        value = args.get(key)
        items = value if isinstance(value, list) else ([] if value in (None, "") else [value])
        for item in items:
            if isinstance(item, dict):
                item = item.get("id")
            if isinstance(item, (dict, list)):
                continue
            n = account_key(platform, item)
            if n and n not in out:
                out.append(n)
    return out


@dataclass
class AccountRow:
    platform: str
    id: str
    name: str
    currency: str | None
    status: str | None
    business: str | None
    enabled: bool

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


async def list_connections(db: AsyncSession, user_id: uuid.UUID) -> list[Connection]:
    return list((await db.execute(select(Connection).where(Connection.user_id == user_id))).scalars().all())


async def accounts_for(
    db: AsyncSession, user_id: uuid.UUID, plan: Plan, conns: list[Connection] | None = None
) -> list[AccountRow]:
    """All ad accounts across the user's connections, and which ones the AI may use.
    If the user never chose, the first `plan.accounts` accounts are enabled (Meta, Google, then the others);
    after a downgrade only the first ones within the limit stay enabled."""
    connections = conns if conns is not None else await list_connections(db, user_id)
    rows: list[AccountRow] = []
    any_choice = False
    from app.services.platforms.registry import SPECS

    for platform in ("meta", "google", *SPECS):
        c = next((x for x in connections if x.platform == platform), None)
        if c is None:
            continue
        chosen_raw = (c.metadata_ or {}).get("enabled_accounts")
        chosen = {str(x) for x in chosen_raw} if isinstance(chosen_raw, list) else None
        any_choice = any_choice or chosen is not None
        for a in (c.metadata_ or {}).get("ad_accounts") or []:
            aid = account_key(platform, a.get("id"))
            rows.append(
                AccountRow(
                    platform,
                    aid,
                    a.get("name") or aid,
                    a.get("currency"),
                    a.get("status"),
                    a.get("business"),
                    enabled=bool(chosen and aid in chosen),
                )
            )
    if not any_choice:
        for r in rows[: plan.accounts]:
            r.enabled = True
    count = 0
    for r in rows:
        if r.enabled:
            count += 1
            if count > plan.accounts:
                r.enabled = False
    return rows


async def save_enabled_accounts(db: AsyncSession, user_id: uuid.UUID, enabled: list[str]) -> None:
    for c in await list_connections(db, user_id):
        wanted = {account_key(c.platform, x) for x in enabled}
        ids = [account_key(c.platform, a.get("id")) for a in (c.metadata_ or {}).get("ad_accounts") or []]
        c.metadata_ = {**(c.metadata_ or {}), "enabled_accounts": [i for i in ids if i in wanted]}
    await db.flush()


# ---------------- Trace formatting ----------------

MAX_RESPONSE_CHARS = 20_000
_SECRET_RE = re.compile(
    r"(access_token|appsecret_proof|refresh_token|client_secret|developer[-_]token|authorization)(\"?\s*[:=]\s*\"?)([^\"&\s,}]+)",
    re.I,
)
_TOKENISH_RE = re.compile(r"\b(EAA[A-Za-z0-9]{20,}|ya29\.[\w-]{20,}|1//[\w-]{20,})")


def scrub(text: str) -> str:
    """Removes token-looking values before anything is written to the log."""
    return _TOKENISH_RE.sub("***redacted***", _SECRET_RE.sub(r"\1\2***redacted***", text))


def args_for_log(value: Any) -> Any:
    """Tool arguments as stored: long strings (e.g. base64 uploads) cut down, secrets scrubbed."""
    if isinstance(value, str):
        return f"{value[:80]}… [{len(value)} chars]" if len(value) > 500 else scrub(value)
    if isinstance(value, list):
        return [args_for_log(v) for v in value[:200]]
    if isinstance(value, dict):
        return {k: args_for_log(v) for k, v in value.items()}
    return value


def response_for_log(content: list[dict[str, Any]] | None) -> tuple[Any, int]:
    """What we keep of a tool response: parsed JSON when small enough, else a truncated text preview."""
    text = scrub(
        "\n".join(
            c.get("text", "") if c.get("type") == "text" else f"[{c.get('type', 'content')}]" for c in content or []
        )
    )
    size = len(text.encode())
    if len(text) > MAX_RESPONSE_CHARS:
        return {"truncated": True, "chars": len(text), "text": text[:MAX_RESPONSE_CHARS]}, size
    try:
        return json.loads(text), size
    except (ValueError, TypeError):
        return {"text": text}, size
