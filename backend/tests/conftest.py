"""Test setup: a dedicated local database (venxr_test), migrations applied once, an ASGI test client.

Run: `docker start venxr-postgres` then `.venv/bin/pytest` from backend/.
Override the database with TEST_DATABASE_URL. Tests never touch the database in .env.
"""

from __future__ import annotations

import os
import uuid

os.environ["DATABASE_URL"] = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/venxr_test"
)
os.environ["DATABASE_SSL"] = "disable"
os.environ["BASE_URL"] = "http://testserver"
os.environ["NODE_ENV"] = "test"
os.environ["ADMIN_EMAILS"] = "super@example.test"
os.environ["RESEND_API_KEY"] = ""  # emails go to the log
os.environ.setdefault("ENCRYPTION_KEY", "MDEyMzQ1Njc4OTAxMjM0NTY3ODkwMTIzNDU2Nzg5MDE=")

import httpx  # noqa: E402
import pytest  # noqa: E402

from app.core.config import get_settings  # noqa: E402

get_settings.cache_clear()

from app.core import ratelimit  # noqa: E402
from app.core.database import dispose_engine, sessionmaker  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.db.migrate import migrate  # noqa: E402
from app.db.models import User  # noqa: E402
from app.main import create_app  # noqa: E402
from app.services import sessions  # noqa: E402

CSRF = {"X-Requested-With": "venxr"}


@pytest.fixture(scope="session", autouse=True)
async def _database():
    await migrate()
    yield
    await dispose_engine()


@pytest.fixture(autouse=True)
def _fresh_limits():
    """Each test starts with empty rate-limit counters and session cache."""
    ratelimit.store.reset()
    sessions.clear_cache()


@pytest.fixture(autouse=True)
def _no_connectors_process(monkeypatch):
    """Tests never reach a real connectors process (one may be running for local development): its port points
    nowhere, and tests that need connectors fake them."""
    from app.mcp import connectors_client

    monkeypatch.setattr(get_settings(), "connectors_port", 9)  # discard port: nothing listens
    connectors_client._cache.clear()
    yield
    connectors_client._cache.clear()


@pytest.fixture(scope="session")
def app():
    return create_app()


@pytest.fixture
async def client(app):
    """Anonymous client. Lifespan isn't run: no tool services are started in tests."""
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver", headers=CSRF) as c:
        yield c


def unique_email(prefix: str = "user") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}@example.test"


async def make_user(email: str | None = None, password: str | None = "test-pass-123", **fields) -> User:
    async with sessionmaker()() as db:
        user = User(
            email=(email or unique_email()).lower(),
            password_hash=hash_password(password) if password else None,
            **fields,
        )
        db.add(user)
        await db.commit()
        await db.refresh(user)
        return user


@pytest.fixture
async def user_client(app):
    """A client signed in as a fresh user. Yields (client, user)."""
    user = await make_user()
    async with sessionmaker()() as db:
        raw = await sessions.create_session(db, user.id)
        await db.commit()
    transport = httpx.ASGITransport(app=app, client=("127.0.0.2", 50000))
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver", headers=CSRF, cookies={"sid": raw}
    ) as c:
        yield c, user


@pytest.fixture
async def admin_client(app):
    """A client signed in as a super admin (email in ADMIN_EMAILS). Yields (client, user)."""
    async with sessionmaker()() as db:
        existing = (await db.execute(User.__table__.select().where(User.email == "super@example.test"))).first()
    user = await make_user("super@example.test") if not existing else None
    async with sessionmaker()() as db:
        if user is None:
            user = await db.get(User, existing.id)
        raw = await sessions.create_session(db, user.id)
        await db.commit()
    transport = httpx.ASGITransport(app=app, client=("127.0.0.3", 50000))
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver", headers=CSRF, cookies={"sid": raw}
    ) as c:
        yield c, user
