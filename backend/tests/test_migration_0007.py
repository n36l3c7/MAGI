"""Migration 0007: archived collections and the admin role flag, down and up again."""

import asyncio

import pytest
from alembic import command
from sqlalchemy import inspect, text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from tests.conftest import alembic_config

pytestmark = pytest.mark.integration


async def _state(url: URL) -> tuple[set[str], set[str], list[str]]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            collections = await conn.run_sync(
                lambda c: {col["name"] for col in inspect(c).get_columns("collections")}
            )
            roles = await conn.run_sync(
                lambda c: {col["name"] for col in inspect(c).get_columns("roles")}
            )
            admins: list[str] = []
            if "is_admin_role" in roles:
                admins = list(
                    (await conn.execute(text("SELECT name FROM roles WHERE is_admin_role")))
                    .scalars()
                    .all()
                )
            return collections, roles, admins
    finally:
        await engine.dispose()


def test_0007_downgrade_and_upgrade(test_database: URL) -> None:
    cfg = alembic_config()
    collections, roles, admins = asyncio.run(_state(test_database))
    assert "archived_at" in collections and "is_admin_role" in roles and admins == ["admin"]

    command.downgrade(cfg, "0006")
    collections, roles, _ = asyncio.run(_state(test_database))
    assert "archived_at" not in collections and "is_admin_role" not in roles

    command.upgrade(cfg, "head")
    assert asyncio.run(_state(test_database))[2] == ["admin"]
