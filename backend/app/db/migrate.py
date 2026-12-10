"""Applies backend/migrations/*.sql in order, once each, tracked in schema_migrations.

Compatible with the table the previous Node version created, so existing databases continue where they are.
Run directly with `python -m app.db.migrate`.
"""

from __future__ import annotations

import asyncio
import logging

from sqlalchemy import text

from app.core.config import BACKEND_DIR
from app.core.database import dispose_engine, get_engine

log = logging.getLogger("venxr.migrate")
MIGRATIONS_DIR = BACKEND_DIR / "migrations"


async def migrate() -> list[str]:
    applied_now: list[str] = []
    async with get_engine().begin() as conn:
        await conn.execute(
            text(
                "create table if not exists schema_migrations "
                "(name text primary key, applied_at timestamptz not null default now())"
            )
        )
        done = {r[0] for r in (await conn.execute(text("select name from schema_migrations"))).all()}

    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        if path.name in done:
            continue
        log.info("applying %s", path.name)
        sql = path.read_text(encoding="utf-8")
        async with get_engine().begin() as conn:  # one transaction per file
            raw = await conn.get_raw_connection()
            await raw.driver_connection.execute(sql)  # asyncpg runs multi-statement scripts
            await conn.execute(text("insert into schema_migrations(name) values (:n)"), {"n": path.name})
        applied_now.append(path.name)
    return applied_now


async def _main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    applied = await migrate()
    print(f"applied: {', '.join(applied)}" if applied else "up to date")
    await dispose_engine()


if __name__ == "__main__":
    asyncio.run(_main())
