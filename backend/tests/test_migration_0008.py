"""Migration 0008: OpenAI and Gemini rows, recorded health columns; down and up again."""

import asyncio
from typing import Any

import pytest
from alembic import command
from sqlalchemy import inspect, text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from tests.conftest import alembic_config

pytestmark = pytest.mark.integration


async def _run(url: URL, work: Any) -> Any:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as conn:
            return await work(conn)
    finally:
        await engine.dispose()


async def _state(url: URL) -> tuple[set[str], dict[str, tuple[str, bool]]]:
    async def work(conn: Any) -> tuple[set[str], dict[str, tuple[str, bool]]]:
        columns = await conn.run_sync(
            lambda c: {col["name"] for col in inspect(c).get_columns("providers")}
        )
        rows = (await conn.execute(text("SELECT id, kind, enabled FROM providers"))).all()
        return columns, {r.id: (r.kind, r.enabled) for r in rows}

    result: tuple[set[str], dict[str, tuple[str, bool]]] = await _run(url, work)
    return result


def test_0008_seeds_and_round_trips(test_database: URL) -> None:
    cfg = alembic_config()
    columns, rows = asyncio.run(_state(test_database))
    assert {"health_status", "health_detail", "health_checked_at"} <= columns
    assert rows["openai"] == ("openai", False) and rows["gemini"] == ("gemini", False)

    command.downgrade(cfg, "0007")
    columns, rows = asyncio.run(_state(test_database))
    assert not {"health_status", "health_detail", "health_checked_at"} & columns
    assert set(rows) == {"claude", "local"}  # untouched rows are removed

    command.upgrade(cfg, "head")
    command.upgrade(cfg, "head")  # idempotent
    _, rows = asyncio.run(_state(test_database))
    assert rows["openai"] == ("openai", False) and rows["gemini"] == ("gemini", False)


def test_0008_downgrade_keeps_what_was_configured_or_used(test_database: URL) -> None:
    cfg = alembic_config()

    async def configure(conn: Any) -> None:
        await conn.execute(text("UPDATE providers SET enabled = true WHERE id = 'openai'"))
        await conn.execute(
            text(
                "UPDATE providers SET settings = '{\"project\": \"my-project\"}' WHERE id='gemini'"
            )
        )

    asyncio.run(_run(test_database, configure))
    try:
        command.downgrade(cfg, "0007")
        _, rows = asyncio.run(_state(test_database))
        assert {"openai", "gemini"} <= set(rows)  # an administrator's work is not deleted
    finally:
        command.upgrade(cfg, "head")

        async def reset(conn: Any) -> None:
            await conn.execute(
                text(
                    "UPDATE providers SET enabled = false, settings = '{}' "
                    "WHERE id IN ('openai', 'gemini')"
                )
            )

        asyncio.run(_run(test_database, reset))


def test_0008_downgrade_keeps_a_provider_a_session_uses(test_database: URL) -> None:
    cfg = alembic_config()

    async def use(conn: Any) -> None:
        await conn.execute(
            text(
                "INSERT INTO users (id, username, display_name, password_hash, role_id) "
                "SELECT gen_random_uuid(), 'mig-user', 'M', 'x', id FROM roles LIMIT 1"
            )
        )
        await conn.execute(
            text(
                "INSERT INTO sessions (id, owner_id, title, provider, model) "
                "SELECT gen_random_uuid(), id, 't', 'openai', 'm' FROM users "
                "WHERE username = 'mig-user'"
            )
        )

    asyncio.run(_run(test_database, use))
    try:
        command.downgrade(cfg, "0007")  # would fail on the foreign key if the row went
        _, rows = asyncio.run(_state(test_database))
        assert "openai" in rows and "gemini" not in rows
    finally:
        command.upgrade(cfg, "head")

        async def clean(conn: Any) -> None:
            await conn.execute(text("DELETE FROM sessions WHERE title = 't' AND model = 'm'"))
            await conn.execute(text("DELETE FROM users WHERE username = 'mig-user'"))

        asyncio.run(_run(test_database, clean))


def test_0008_downgrade_keeps_a_provider_a_collection_allows(test_database: URL) -> None:
    cfg = alembic_config()

    async def allow(conn: Any) -> None:
        await conn.execute(
            text(
                "UPDATE collections SET allowed_providers = "
                "array_append(allowed_providers, 'gemini') WHERE name = 'General'"
            )
        )

    async def disallow(conn: Any) -> None:
        await conn.execute(
            text(
                "UPDATE collections SET allowed_providers = "
                "array_remove(allowed_providers, 'gemini')"
            )
        )

    asyncio.run(_run(test_database, allow))
    try:
        command.downgrade(cfg, "0007")
        _, rows = asyncio.run(_state(test_database))
        assert "gemini" in rows and "openai" not in rows
    finally:
        command.upgrade(cfg, "head")
        asyncio.run(_run(test_database, disallow))
