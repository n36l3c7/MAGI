"""Shared fixtures.

Database tests run against a dedicated ``<dbname>_test`` database, recreated once
per test session from the Alembic migrations and reset before each test. When
PostgreSQL is unreachable those tests are skipped, unless ``MAGI_REQUIRE_DB=1``.
"""

import asyncio
import os
import tempfile
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

BACKEND_DIR = Path(__file__).resolve().parents[1]

os.environ.setdefault("MAGI_SECRET_KEY", "test-secret-key-not-for-production-0123456789")
# Explicit, so no test depends on the production default. Tests that need production
# behaviour patch the settings themselves.
os.environ["MAGI_ENVIRONMENT"] = "development"
# Cheap Argon2 parameters: tests hash many passwords.
os.environ.setdefault("MAGI_ARGON2_TIME_COST", "1")
os.environ.setdefault("MAGI_ARGON2_MEMORY_COST", "1024")
os.environ.setdefault("MAGI_ARGON2_PARALLELISM", "1")
# Uploaded originals go to a throwaway directory, never to the project.
os.environ["MAGI_DATA_DIR"] = tempfile.mkdtemp(prefix="magi-test-data-")
# Deterministic fake embeddings, no model download, no background indexer: tests index
# synchronously with ``indexer.index_document``.
os.environ["MAGI_EMBEDDER"] = "fake"
os.environ["MAGI_INDEXER_ENABLED"] = "false"
# Similarity floor for semantic-only hits, suited to the fake embedder's vectors.
os.environ["MAGI_SEARCH_SEMANTIC_MIN_SIMILARITY"] = "0.15"
# No test may reach a real provider, whatever the root .env says.
os.environ["ANTHROPIC_API_KEY"] = ""
os.environ["OLLAMA_BASE_URL"] = ""
os.environ["OPENAI_API_KEY"] = ""
os.environ["GOOGLE_CLOUD_PROJECT"] = ""
os.environ["GOOGLE_CLOUD_LOCATION"] = ""
# No background health checks (tests record results themselves), no status caching.
os.environ["MAGI_PROVIDER_HEALTH_INTERVAL_SECONDS"] = "0"
os.environ["MAGI_STATUS_CACHE_SECONDS"] = "0"
# Tests publish drafts back to back; the rate limit has its own test.
os.environ["MAGI_DRAFT_MIN_INTERVAL_MS"] = "0"
# Without a root .env (which Settings reads as a fallback) point at a local default.
if not (BACKEND_DIR.parent / ".env").exists():
    os.environ.setdefault("DATABASE_URL", "postgresql://magi:magi@127.0.0.1:5432/magi")

from magi.config import Settings, get_settings  # noqa: E402


def _derive_test_url() -> URL:
    configured = make_url(Settings().async_database_url)  # type: ignore[call-arg]
    name = configured.database or "magi"
    return configured.set(database=name if name.endswith("_test") else f"{name}_test")


TEST_DATABASE_URL = _derive_test_url()
# Everything that reads settings from now on (app, Alembic, CLI subprocesses) uses
# the test database, never the development one.
os.environ["DATABASE_URL"] = TEST_DATABASE_URL.render_as_string(hide_password=False)
get_settings.cache_clear()

from magi import db  # noqa: E402
from magi.casper import auth_service  # noqa: E402
from magi.casper.clock import FakeClock, get_clock  # noqa: E402
from magi.casper.models import LoginState, Role, User  # noqa: E402
from magi.main import create_app  # noqa: E402
from tests.fake_provider import FakeProvider  # noqa: E402

DEFAULT_PASSWORD = "correct horse battery staple"  # noqa: S105

_seed_rows: dict[str, list[dict[str, Any]]] = {}


# --- database lifecycle --------------------------------------------------------------


def alembic_config() -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    return cfg


async def _recreate_database() -> None:
    name = TEST_DATABASE_URL.database
    if not name or not name.endswith("_test"):  # pragma: no cover - safety net
        raise RuntimeError(f"Refusing to recreate non-test database {name!r}")
    admin = create_async_engine(
        TEST_DATABASE_URL.set(database="postgres"), isolation_level="AUTOCOMMIT", poolclass=NullPool
    )
    try:
        async with admin.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
            await conn.execute(text(f'CREATE DATABASE "{name}"'))
    finally:
        await admin.dispose()


def _tables() -> Sequence[Any]:
    return list(db.Base.metadata.sorted_tables)


async def _snapshot_seed() -> None:
    engine = create_async_engine(TEST_DATABASE_URL, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            for table in _tables():
                rows = (await conn.execute(select(table))).mappings().all()
                _seed_rows[table.name] = [dict(r) for r in rows]
    finally:
        await engine.dispose()


async def reset_database() -> None:
    """Empty every table and restore the rows the migrations seeded."""
    engine = create_async_engine(TEST_DATABASE_URL, poolclass=NullPool)
    try:
        async with engine.begin() as conn:
            # TRUNCATE rewrites every index of every table and gets slow as the schema
            # grows. Deleting only from tables that hold rows is much faster; triggers
            # (foreign keys, the audit log guard) are switched off for this transaction.
            tables = _tables()
            probe = " UNION ALL ".join(
                f"SELECT '{t.name}' WHERE EXISTS (SELECT 1 FROM \"{t.name}\")"  # noqa: S608
                for t in tables
            )
            non_empty = set((await conn.execute(text(probe))).scalars())
            await conn.execute(text("SET LOCAL session_replication_role = replica"))
            for table in tables:
                if table.name in non_empty:
                    await conn.execute(text(f'DELETE FROM "{table.name}"'))  # noqa: S608
            for table in tables:
                rows = _seed_rows.get(table.name)
                if rows:
                    await conn.execute(table.insert(), rows)
    finally:
        await engine.dispose()


def build_test_schema() -> None:
    from alembic import command

    command.upgrade(alembic_config(), "head")
    asyncio.run(_seed_test_localities())
    asyncio.run(_snapshot_seed())


async def _seed_test_localities() -> None:
    """Tests run without ``OLLAMA_BASE_URL``, so migration 0013 (failing closed) leaves
    the ``local`` provider ``external``. The test baseline is a deployment whose Ollama
    runs locally: ``local`` is classified ``local``. The backfill itself has its own
    test (``test_governance``)."""
    engine = create_async_engine(TEST_DATABASE_URL, poolclass=NullPool)
    try:
        async with engine.begin() as conn:
            await conn.execute(text("UPDATE providers SET locality = 'local' WHERE id = 'local'"))
    finally:
        await engine.dispose()


@pytest.fixture(scope="session")
def test_database() -> Iterator[URL]:
    """Recreate the test database and migrate it to head, once per session."""
    try:
        asyncio.run(_recreate_database())
    except Exception as exc:
        if os.environ.get("MAGI_REQUIRE_DB") == "1":
            pytest.fail(f"Database required but unreachable: {exc!r}")
        pytest.skip("PostgreSQL is not reachable (set DATABASE_URL or start the db service)")
    build_test_schema()
    yield TEST_DATABASE_URL


@pytest.fixture
async def clean_db(test_database: URL) -> AsyncIterator[None]:
    from magi.balthasar import tlp_policy
    from magi.casper import api_keys, instance_settings

    await reset_database()
    tlp_policy.invalidate()  # the seeded policy is back: no cached copy of a test's own
    instance_settings.reset()  # no overrides of a previous test
    api_keys.failures.reset()
    yield
    await db.dispose_engine()


@pytest.fixture
async def require_db(clean_db: None) -> AsyncIterator[None]:
    """Backward-compatible alias: a reachable, clean test database."""
    yield


@pytest.fixture
async def db_session(clean_db: None) -> AsyncIterator[AsyncSession]:
    """A session on the test database for arranging and asserting state."""
    async with db.get_sessionmaker()() as session:
        yield session


# --- application ---------------------------------------------------------------------


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    """Client for endpoints that need no database."""
    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    await db.dispose_engine()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
async def live_runtime(clean_db: None) -> AsyncIterator[None]:
    """Fresh live hub and turn manager; running answers are stopped at teardown, as on
    application shutdown (the test client does not run the lifespan)."""
    from magi.casper import live

    live.reset()
    yield
    await live.shutdown()
    live.reset()


@pytest.fixture
def app(clean_db: None, clock: FakeClock, live_runtime: None) -> Any:
    application = create_app()
    application.dependency_overrides[get_clock] = lambda: clock
    return application


@pytest.fixture
async def api_client(app: Any) -> AsyncIterator[AsyncClient]:
    """Unauthenticated client bound to the test database."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


MakeUser = Callable[..., Awaitable[User]]


@pytest.fixture
def make_user(db_session: AsyncSession, clock: FakeClock) -> MakeUser:
    """Factory: ``await make_user(username=None, *, role="reader", permissions=None, ...)``.

    ``permissions`` (a list) creates a dedicated custom role holding exactly those
    permissions; otherwise ``role`` names an existing role. ``mfa=True`` enables TOTP
    with a fresh secret (read it back with ``security.decrypt_totp_secret``).
    """

    async def _make(
        username: str | None = None,
        *,
        password: str = DEFAULT_PASSWORD,
        role: str = "reader",
        permissions: list[str] | None = None,
        role_mfa_required: bool | None = None,
        must_change_password: bool = False,
        is_active: bool = True,
        mfa: bool = False,
    ) -> User:
        from magi.casper import security

        if permissions is not None:
            role_obj = Role(name=f"custom-{uuid.uuid4().hex[:8]}", permissions=list(permissions))
            db_session.add(role_obj)
            await db_session.flush()
        else:
            role_obj = (
                await db_session.execute(select(Role).where(Role.name == role))
            ).scalar_one()
        if role_mfa_required is not None:
            role_obj.mfa_required = role_mfa_required
        user = User(
            username=username or f"user-{uuid.uuid4().hex[:8]}",
            display_name="Test User",
            password_hash=security.hash_password(password),
            role_id=role_obj.id,
            is_active=is_active,
            must_change_password=must_change_password,
        )
        if mfa:
            user.totp_secret_encrypted = security.encrypt_totp_secret(security.new_totp_secret())
            user.totp_enabled_at = clock.now()
        db_session.add(user)
        await db_session.commit()
        return user

    return _make


AuthHeaders = Callable[..., Awaitable[dict[str, str]]]


@pytest.fixture
def auth_headers(db_session: AsyncSession, clock: FakeClock) -> AuthHeaders:
    """Factory: ``await auth_headers(user, state=LoginState.FULL)`` -> bearer headers.

    Issues a login session directly, skipping the login flow.
    """

    async def _headers(user: User, state: LoginState = LoginState.FULL) -> dict[str, str]:
        issued = await auth_service.create_login_session(db_session, user, state, clock.now())
        await db_session.commit()
        return {"Authorization": f"Bearer {issued.token}"}

    return _headers


ClientFor = Callable[..., Awaitable[AsyncClient]]


@pytest.fixture
async def client_for(app: Any, auth_headers: AuthHeaders) -> AsyncIterator[ClientFor]:
    """Factory: ``await client_for(user)`` -> AsyncClient authenticated as ``user``."""
    opened: list[AsyncClient] = []

    async def _client(user: User, state: LoginState = LoginState.FULL) -> AsyncClient:
        c = AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
            headers=await auth_headers(user, state),
        )
        opened.append(c)
        return c

    yield _client
    for c in opened:
        await c.aclose()


# --- providers -----------------------------------------------------------------------


@pytest.fixture(autouse=True)
def no_test_cooldown(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Tests call ``POST /providers/{id}/test`` back to back; the cooldown has its own test."""
    from magi.casper.routes import providers as provider_routes

    monkeypatch.setattr(provider_routes, "TEST_COOLDOWN_SECONDS", 0.0)
    provider_routes._last_test.clear()
    yield


@pytest.fixture
async def fake_provider(db_session: AsyncSession) -> AsyncIterator[FakeProvider]:
    """Providers ``claude`` and ``local`` enabled and served by one FakeProvider.

    Configure the returned object before the request that uses it.
    """
    from magi.balthasar.registry import registry

    fake = FakeProvider()
    # ``claude`` is classified ``trusted`` here: under the default TLP policy that lets
    # it read every level but RED, so the tests written before the TLP policy keep
    # exercising the collection and document lists alone. The TLP tests set the
    # localities they need.
    await db_session.execute(
        text(
            "UPDATE providers SET enabled = true, "
            "locality = CASE WHEN id = 'claude' THEN 'trusted' ELSE locality END "
            "WHERE id IN ('claude', 'local')"
        )
    )
    await db_session.commit()
    async with (
        registry.override_kind("claude", fake.factory),
        registry.override_kind("openai_compatible", fake.factory),
    ):
        yield fake


# --- knowledge base ------------------------------------------------------------------


@pytest.fixture
async def general_id(db_session: AsyncSession) -> str:
    """Id of the seeded ``General`` collection."""
    row = await db_session.execute(text("SELECT id FROM collections WHERE name = 'General'"))
    return str(row.scalar_one())


@pytest.fixture
def fake_embedder() -> Iterator[Any]:
    """A fresh ``FakeEmbedder`` behind the process-wide embedding runner.

    It records every embedded passage and query, so tests can count model calls.
    """
    from magi.melchior import embedding

    fake = embedding.FakeEmbedder()
    runner = embedding.EmbeddingRunner(fake, batch_size=4)
    previous = embedding.set_runner(runner)
    yield fake
    embedding.set_runner(previous)
    runner.close()
