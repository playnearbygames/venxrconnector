"""The plan's limits on a tool call: calls per month, and which accounts the AI may use.

The monthly count is billable rows in the database + billable rows still queued in the recorder + calls running
right now. A call takes its slot under a per-user lock, so parallel calls can't all pass the last free slot.
(One process; with several workers the overshoot is at most one call per worker.)
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
import weakref
from collections import defaultdict
from collections.abc import AsyncIterator

from app.core.config import get_settings
from app.core.database import sessionmaker
from app.mcp.calls import Blocked
from app.metering.recorder import recorder
from app.services import usage
from app.services.platforms.registry import SPECS
from app.services.subscriptions import plan_for

_locks: weakref.WeakValueDictionary[uuid.UUID, asyncio.Lock] = weakref.WeakValueDictionary()
_running: defaultdict[uuid.UUID, int] = defaultdict(int)


def _base_url() -> str:
    return get_settings().base_url


def _lock(user_id: uuid.UUID) -> asyncio.Lock:
    lock = _locks.get(user_id)
    if lock is None:
        lock = _locks[user_id] = asyncio.Lock()
    return lock


async def enforce_plan(user_id: uuid.UUID, accounts: list[str], platform: str | None = None) -> None:
    """Raises Blocked when the month's calls are used up or the call names an account that isn't enabled."""
    async with sessionmaker()() as db:
        plan, _ = await plan_for(db, user_id)
        used = await usage.calls_this_month(db, user_id) + recorder.pending_for(user_id) + _running[user_id]
        if used >= plan.calls:
            raise Blocked(
                f"Monthly limit reached: {plan.name} plan includes {plan.calls:,} tool calls per month and {used:,} "
                f"have been used. Tell the user they can upgrade at {_base_url()}/pricing (the limit resets on the "
                "1st of the month, UTC)."
            )
        if not accounts:
            return
        rows = await usage.accounts_for(db, user_id, plan)
    rows = [r for r in rows if platform is None or r.platform == platform]
    enabled = {r.id for r in rows if r.enabled}
    known = {r.id for r in rows}
    off = [a for a in accounts if a in known and a not in enabled]
    if off:
        s = "" if plan.accounts == 1 else "s"
        sp = SPECS.get(platform or "")
        word, page = (sp.account_word.capitalize(), f"platforms/{sp.key}") if sp else ("Ad account", "accounts")
        raise Blocked(
            f"{word} {', '.join(off)} is not enabled for AI access. The {plan.name} plan allows {plan.accounts} "
            f"account{s}. Tell the user to enable it at {_base_url()}/dashboard/{page} or upgrade at "
            f"{_base_url()}/pricing."
        )


@contextlib.asynccontextmanager
async def slot(user_id: uuid.UUID, accounts: list[str], platform: str) -> AsyncIterator[None]:
    """Checks the plan and holds one of the month's calls while the tool runs. The caller records the call
    (which then counts through the recorder) before the slot is released."""
    lock = _lock(user_id)
    async with lock:
        await enforce_plan(user_id, accounts, platform)
        _running[user_id] += 1
    try:
        yield
    finally:
        _running[user_id] -= 1
        if _running[user_id] <= 0:
            _running.pop(user_id, None)
