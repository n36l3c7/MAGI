"""Session creation and model change validate the provider and the model."""

import asyncio

import pytest
from alembic import command
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from magi.balthasar.models import ProviderRow
from magi.balthasar.registry import registry
from magi.balthasar.types import ModelInfo
from tests.conftest import ClientFor, MakeUser, alembic_config
from tests.fake_provider import FakeProvider

pytestmark = pytest.mark.integration


async def post(c: AsyncClient, provider: str, model: str = "m1") -> tuple[int, str | None]:
    r = await c.post("/api/v1/sessions", json={"title": "t", "provider": provider, "model": model})
    code = r.json()["detail"]["code"] if r.status_code == 422 and r.json().get("detail") else None
    if isinstance(r.json().get("detail"), list):
        code = "validation"
    return r.status_code, code


async def test_seeded_providers(db_session: AsyncSession) -> None:
    rows = {p.id: p for p in (await db_session.execute(select(ProviderRow))).scalars()}
    assert set(rows) == {"claude", "local", "openai", "gemini"}
    assert rows["claude"].kind == "claude"
    assert rows["local"].kind == "openai_compatible"
    assert (rows["openai"].kind, rows["gemini"].kind) == ("openai", "gemini")
    # claude and local are seeded enabled, openai and gemini disabled; a provider is
    # usable only when it is also configured.
    assert rows["claude"].enabled is True
    assert rows["local"].enabled is True
    assert rows["openai"].enabled is False and rows["gemini"].enabled is False
    assert rows["local"].base_url is None  # resolved from OLLAMA_BASE_URL at run time
    assert all(p.api_key_encrypted is None for p in rows.values())


async def test_unknown_disabled_or_unconfigured_provider_is_rejected(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    c = await client_for(await make_user("owner"))
    assert await post(c, "nope") == (422, "unknown_provider")
    # Seeded state: both enabled, but neither has a key or base URL.
    assert await post(c, "claude") == (422, "provider_unavailable")
    assert await post(c, "local") == (422, "provider_unavailable")
    fake = FakeProvider()
    await db_session.execute(text("UPDATE providers SET enabled = true"))
    await db_session.commit()
    async with registry.override_kind("claude", fake.factory, requires_key=True):
        assert await post(c, "claude") == (422, "provider_unavailable")  # no key anywhere
    async with registry.override_kind("claude", fake.factory):
        assert await post(c, "claude") == (201, None)


async def test_model_is_checked_when_the_provider_lists_models(
    make_user: MakeUser, client_for: ClientFor, fake_provider: FakeProvider
) -> None:
    c = await client_for(await make_user("owner"))
    fake_provider.models = [ModelInfo("m1", "Model one"), ModelInfo("m2", "Model two")]
    assert await post(c, "local", "m1") == (201, None)
    assert await post(c, "local", "missing") == (422, "unknown_model")

    r = await c.post("/api/v1/sessions", json={"title": "t", "provider": "local", "model": "m1"})
    sid = r.json()["id"]
    r = await c.patch(f"/api/v1/sessions/{sid}", json={"model": "missing"})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "unknown_model"
    r = await c.patch(f"/api/v1/sessions/{sid}", json={"model": "m2"})
    assert r.status_code == 200 and r.json()["model"] == "m2"
    r = await c.patch(f"/api/v1/sessions/{sid}", json={"provider": "nope"})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "unknown_provider"
    assert (await c.get(f"/api/v1/sessions/{sid}")).json()["provider"] == "local"


async def test_model_check_skipped_when_provider_unreachable(
    make_user: MakeUser, client_for: ClientFor, fake_provider: FakeProvider
) -> None:
    c = await client_for(await make_user("owner"))
    fake_provider.models = None  # list_models raises ProviderError("unavailable")
    assert await post(c, "local", "anything") == (201, None)


async def test_patch_to_disabled_provider_is_rejected(
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    c = await client_for(await make_user("owner"))
    r = await c.post("/api/v1/sessions", json={"title": "t", "provider": "local", "model": "m"})
    sid = r.json()["id"]
    await db_session.execute(text("UPDATE providers SET enabled = false WHERE id = 'claude'"))
    await db_session.commit()
    r = await c.patch(f"/api/v1/sessions/{sid}", json={"provider": "claude"})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "provider_unavailable"
    # Title-only changes do not re-validate the provider.
    await db_session.execute(text("UPDATE providers SET enabled = false"))
    await db_session.commit()
    assert (await c.patch(f"/api/v1/sessions/{sid}", json={"title": "x"})).status_code == 200


async def test_non_owner_cannot_probe_models_through_patch(
    make_user: MakeUser, client_for: ClientFor, fake_provider: FakeProvider
) -> None:
    owner = await client_for(await make_user("owner"))
    r = await owner.post("/api/v1/sessions", json={"title": "t", "provider": "local", "model": "m"})
    sid = r.json()["id"]
    peer = await client_for(await make_user("peer"))
    r = await peer.patch(f"/api/v1/sessions/{sid}", json={"model": "x"})
    assert r.status_code == 404
    await owner.patch(f"/api/v1/sessions/{sid}", json={"visibility": "shared"})
    r = await peer.patch(f"/api/v1/sessions/{sid}", json={"model": "x"})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "not_session_owner"


# --- migration 0004 ------------------------------------------------------------------


async def _schema(url: URL) -> tuple[set[str], int]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            tables = {
                r[0]
                for r in await conn.execute(
                    text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                )
            }
            fk = (
                await conn.execute(
                    text(
                        "SELECT count(*) FROM pg_constraint "
                        "WHERE conname = 'sessions_provider_fkey'"
                    )
                )
            ).scalar_one()
            return tables, int(fk)
    finally:
        await engine.dispose()


def test_0004_downgrade_and_upgrade(test_database: URL) -> None:
    cfg = alembic_config()
    tables, fk = asyncio.run(_schema(test_database))
    assert {"providers", "messages"} <= tables and fk == 1
    command.downgrade(cfg, "0003")
    tables, fk = asyncio.run(_schema(test_database))
    assert not {"providers", "messages"} & tables and fk == 0
    assert "sessions" in tables
    asyncio.run(_insert_legacy_sessions(test_database))
    command.upgrade(cfg, "head")
    tables, fk = asyncio.run(_schema(test_database))
    assert {"providers", "messages"} <= tables and fk == 1
    assert asyncio.run(_legacy_providers(test_database)) == {
        "legacy-claude": "claude",
        "legacy-other": "local",
        "legacy-local": "local",
    }


async def _insert_legacy_sessions(url: URL) -> None:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM sessions"))
            user_id = (
                await conn.execute(
                    text(
                        "INSERT INTO users (username, display_name, role_id) "
                        "SELECT 'legacy', 'Legacy', id FROM roles WHERE name = 'reader' "
                        "RETURNING id"
                    )
                )
            ).scalar_one()
            for title, provider in [
                ("legacy-claude", "Claude"),
                ("legacy-other", "openai"),
                ("legacy-local", "local"),
            ]:
                await conn.execute(
                    text(
                        "INSERT INTO sessions (owner_id, title, provider, model) "
                        "VALUES (:o, :t, :p, 'm')"
                    ),
                    {"o": user_id, "t": title, "p": provider},
                )
    finally:
        await engine.dispose()


async def _legacy_providers(url: URL) -> dict[str, str]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            rows = await conn.execute(
                text("SELECT title, provider FROM sessions WHERE title LIKE 'legacy-%'")
            )
            return {r[0]: r[1] for r in rows}
    finally:
        await engine.dispose()
