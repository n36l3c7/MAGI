"""Migration 0002: schema, seeded roles, downgrade and upgrade again."""

import asyncio

import pytest
from alembic import command
from sqlalchemy import inspect, select, text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from magi.casper import permissions
from magi.casper.models import Role
from tests.conftest import alembic_config

pytestmark = pytest.mark.integration

CASPER_TABLES = {
    "roles",
    "users",
    "recovery_codes",
    "login_sessions",
    "instance_settings",
    "sessions",
    "audit_events",
}


async def _tables(url: URL) -> set[str]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            return set(await conn.run_sync(lambda c: inspect(c).get_table_names()))
    finally:
        await engine.dispose()


async def test_seeded_roles_have_exact_permissions(db_session: AsyncSession) -> None:
    roles = {r.name: r for r in (await db_session.execute(select(Role))).scalars()}
    assert set(roles) == {"reader", "editor", "admin"}
    assert all(r.is_system and not r.mfa_required for r in roles.values())
    assert set(roles["reader"].permissions) == {
        "sessions.use",
        "sessions.collaborate",
        "documents.read_shared",
        "documents.write_own",
        "api_keys.use",
        "comments.write",
    }
    assert set(roles["editor"].permissions) == {
        "sessions.use",
        "sessions.collaborate",
        "sessions.autonomy",
        "sessions.tools.approve",
        "documents.read_shared",
        "documents.write_own",
        "documents.edit_shared",
        "documents.share_own",
        "entities.edit",
        "evaluation.read",
        "api_keys.use",
        "comments.write",
        "templates.manage",
        "integrations.nik.use",
    }
    assert set(roles["admin"].permissions) == permissions.ALL_PERMISSIONS
    assert set(roles["reader"].permissions) == permissions.READER_PERMISSIONS
    assert set(roles["editor"].permissions) == permissions.EDITOR_PERMISSIONS
    for role in roles.values():
        assert len(role.permissions) == len(set(role.permissions))


def test_downgrade_to_0001_and_upgrade_again(test_database: URL) -> None:
    cfg = alembic_config()
    assert CASPER_TABLES <= asyncio.run(_tables(test_database))

    command.downgrade(cfg, "0001")
    remaining = asyncio.run(_tables(test_database))
    assert not CASPER_TABLES & remaining
    assert remaining == {"alembic_version"}

    command.upgrade(cfg, "head")
    assert CASPER_TABLES <= asyncio.run(_tables(test_database))


async def _audit_guards(url: URL) -> tuple[bool, str]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            trigger = (
                await conn.execute(
                    text("SELECT count(*) FROM pg_trigger WHERE tgname = 'audit_events_immutable'")
                )
            ).scalar_one()
            delete_rule = (
                await conn.execute(
                    text(
                        "SELECT confdeltype::text FROM pg_constraint "
                        "WHERE conname = 'audit_events_actor_id_fkey'"
                    )
                )
            ).scalar_one()
            return bool(trigger), str(delete_rule)
    finally:
        await engine.dispose()


def test_0003_downgrade_and_upgrade(test_database: URL) -> None:
    cfg = alembic_config()
    # "a" = no action, "n" = set null
    assert asyncio.run(_audit_guards(test_database)) == (True, "a")
    command.downgrade(cfg, "0002")
    assert asyncio.run(_audit_guards(test_database)) == (False, "n")
    command.upgrade(cfg, "head")
    assert asyncio.run(_audit_guards(test_database)) == (True, "a")
