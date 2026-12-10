"""Writes tool_calls rows (and token `last_used_at` touches) in the background, in batches, without losing
billable rows.

- A call is queued in memory and written within moments; the quota counts queued rows (`pending_for`) so it is
  exact before they reach the database.
- A failed write is retried with backoff. Rows the database still refuses are appended to a spill file
  (settings.call_spill_file), and so is anything left queued at shutdown or when the queue is full. The spill
  file is written to the database on the next start, with each row's original time.
- `last_used_at` touches are best effort: dropped rather than retried.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import uuid
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import insert, update

from app.core.config import get_settings
from app.core.database import sessionmaker
from app.core.middleware import utcnow
from app.db.models import McpToken, OAuthToken, ToolCall

log = logging.getLogger("venxr.metering")

_UUID_KEYS = ("user_id", "mcp_token_id", "oauth_token_id")


def _to_json(row: dict[str, Any]) -> str:
    return json.dumps(row, default=lambda v: v.isoformat() if isinstance(v, datetime) else str(v))


def _from_json(line: str) -> dict[str, Any]:
    row = json.loads(line)
    for k in _UUID_KEYS:
        if row.get(k):
            row[k] = uuid.UUID(row[k])
    if row.get("created_at"):
        row["created_at"] = datetime.fromisoformat(row["created_at"])
    return row


def _take_spilled() -> list[dict[str, Any]]:
    """The spill file's rows, removing the file (rows spilled meanwhile start a new one). A ".replaying" file left
    by a run that stopped halfway is picked up too."""
    path = Path(get_settings().call_spill_file)
    work = path.with_suffix(".replaying")
    if path.exists():
        with work.open("a", encoding="utf-8") as out:
            out.write(path.read_text(encoding="utf-8"))
        path.unlink()
    if not work.exists():
        return []
    rows = [_from_json(line) for line in work.read_text(encoding="utf-8").splitlines() if line.strip()]
    work.unlink()
    return rows


class CallRecorder:
    BATCH = 200
    MAX_QUEUE = 20_000
    TOUCH_EVERY = 60.0
    RETRY_DELAYS = (0.5, 2.0, 5.0)  # then the rows go to the spill file

    def __init__(self) -> None:
        self._queue: asyncio.Queue[tuple[str, Any]] | None = None
        self._task: asyncio.Task | None = None
        self._pending: defaultdict[uuid.UUID, int] = defaultdict(int)
        self._touched: dict[uuid.UUID, float] = {}

    # ---------------- public ----------------

    def start(self) -> None:
        if self._queue is None:
            self._queue = asyncio.Queue(self.MAX_QUEUE)
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="tool-call-recorder")

    def pending_for(self, user_id: uuid.UUID) -> int:
        """Billable calls queued but not yet in the database."""
        return self._pending.get(user_id, 0)

    def record(self, row: dict[str, Any]) -> None:
        """Queues one tool_calls row. Never drops it: when the queue is full it goes to the spill file."""
        row.setdefault("created_at", utcnow())
        if not self._put(("call", row)):
            log.error("tool-call queue full; keeping the row in the spill file")
            self._spill([row])
            return
        if row.get("billable") and row.get("user_id"):
            self._pending[row["user_id"]] += 1

    def touch(self, kind: Literal["link", "oauth"], token_id: uuid.UUID) -> None:
        now = time.monotonic()
        if now - self._touched.get(token_id, 0.0) < self.TOUCH_EVERY:
            return
        if len(self._touched) > 50_000:
            self._touched.clear()
        self._touched[token_id] = now
        self._put((kind, token_id))

    async def flush(self) -> None:
        """Waits until everything queued so far is written (or spilled)."""
        if self._queue is not None and self._task is not None and not self._task.done():
            await self._queue.join()

    async def stop(self, grace: float = 10.0) -> None:
        """Flushes (bounded by `grace` seconds), spills whatever is still queued, and stops."""
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.flush(), grace)
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
        if self._queue is not None:
            left = []
            while not self._queue.empty():
                kind, item = self._queue.get_nowait()
                if kind == "call":
                    left.append(item)
            if left:
                log.warning("shutting down with %d tool-call rows unwritten; spilled", len(left))
                self._spill(left)
        self._task, self._queue = None, None
        self._pending.clear()

    async def replay_spilled(self) -> int:
        """Writes rows left in the spill file by an earlier run (at startup). Returns how many were written."""
        rows = _take_spilled()
        if not rows:
            return 0
        try:
            for i in range(0, len(rows), self.BATCH):
                await self._insert(rows[i : i + self.BATCH])
        except Exception:
            log.exception("couldn't write %d spilled tool-call rows yet; kept for the next start", len(rows))
            self._spill(rows)
            return 0
        log.info("wrote %d tool-call rows spilled by an earlier run", len(rows))
        return len(rows)

    # ---------------- internals ----------------

    def _put(self, item: tuple[str, Any]) -> bool:
        self.start()
        assert self._queue is not None
        try:
            self._queue.put_nowait(item)
            return True
        except asyncio.QueueFull:
            return False

    async def _run(self) -> None:
        assert self._queue is not None
        q = self._queue
        while True:
            batch = [await q.get()]
            while len(batch) < self.BATCH and not q.empty():
                batch.append(q.get_nowait())
            calls = [item for kind, item in batch if kind == "call"]
            try:
                await self._write_calls(calls)
                await self._write_touches(batch)
            finally:
                for row in calls:
                    if row.get("billable") and row.get("user_id"):
                        self._release(row["user_id"])
                for _ in batch:
                    q.task_done()

    async def _write_calls(self, rows: list[dict[str, Any]]) -> None:
        if not rows:
            return
        for delay in (*self.RETRY_DELAYS, None):
            try:
                await self._insert(rows)
                return
            except Exception:  # noqa: BLE001 - retried, then kept in the spill file
                if delay is None:
                    break
                log.warning("writing %d tool-call rows failed; retrying in %.1fs", len(rows), delay)
                await asyncio.sleep(delay)
        log.exception("couldn't write %d tool-call rows; keeping them in the spill file", len(rows))
        self._spill(rows)

    @staticmethod
    async def _insert(rows: list[dict[str, Any]]) -> None:
        # Keys with None are left out so they're stored as SQL NULL (not JSON null).
        clean = [{k: v for k, v in row.items() if v is not None} for row in rows]
        async with sessionmaker()() as db:
            await db.execute(insert(ToolCall), clean)
            await db.commit()

    @staticmethod
    async def _write_touches(batch: list[tuple[str, Any]]) -> None:
        links = [item for kind, item in batch if kind == "link"]
        oauths = [item for kind, item in batch if kind == "oauth"]
        if not (links or oauths):
            return
        try:
            async with sessionmaker()() as db:
                now = utcnow()
                if links:
                    await db.execute(update(McpToken).where(McpToken.id.in_(links)).values(last_used_at=now))
                if oauths:
                    await db.execute(update(OAuthToken).where(OAuthToken.id.in_(oauths)).values(last_used_at=now))
                await db.commit()
        except Exception:  # noqa: BLE001 - best effort
            log.exception("failed to update last_used_at")

    def _release(self, user_id: uuid.UUID) -> None:
        left = self._pending.get(user_id, 0) - 1
        if left > 0:
            self._pending[user_id] = left
        else:
            self._pending.pop(user_id, None)

    @staticmethod
    def _spill(rows: list[dict[str, Any]]) -> None:
        path = Path(get_settings().call_spill_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            for row in rows:
                f.write(_to_json(row) + "\n")


recorder = CallRecorder()
