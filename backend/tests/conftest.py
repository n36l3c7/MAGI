import os
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

os.environ.setdefault("MAGI_SECRET_KEY", "test-secret-key-not-for-production")
# Without a root .env (which Settings reads as a fallback) point at a local default.
if not (Path(__file__).resolve().parents[2] / ".env").exists():
    os.environ.setdefault("DATABASE_URL", "postgresql://magi:magi@localhost:5432/magi")

from magi import db  # noqa: E402
from magi.main import create_app  # noqa: E402


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    await db.dispose_engine()


@pytest.fixture
async def require_db() -> AsyncIterator[None]:
    """Skip when the database is unreachable, unless MAGI_REQUIRE_DB=1."""
    try:
        await db.ping()
    except Exception as exc:
        await db.dispose_engine()
        if os.environ.get("MAGI_REQUIRE_DB") == "1":
            pytest.fail(f"Database required but unreachable: {exc!r}")
        pytest.skip("PostgreSQL is not reachable (set DATABASE_URL or start the db service)")
    yield
    await db.dispose_engine()
