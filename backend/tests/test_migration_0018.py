"""Migration 0018: short-lived tables are unlogged, only administrators get the new
permission, a deleted account survives the downgrade without credentials."""

import pytest
from alembic import command
from sqlalchemy.engine import URL

from tests.conftest import alembic_config
from tests.test_migration_0009 import columns, run, tables

pytestmark = pytest.mark.integration

NEW_TABLES = {
    "api_instances",
    "live_presence",
    "live_answers",
    "live_drafts",
    "model_calls_in_flight",
}


def _holders(url: URL) -> set[str]:
    rows = run(url, "SELECT name FROM roles WHERE 'users.delete' = ANY(permissions)")
    return {name for (name,) in rows}


def test_0018_over_existing_rows_down_and_up_again(test_database: URL) -> None:
    url, cfg = test_database, alembic_config()
    command.downgrade(cfg, "0017")
    try:
        assert not NEW_TABLES & tables(url) and "deleted_at" not in columns(url, "users")
        assert _holders(url) == set()
        run(url, "INSERT INTO roles (name, permissions) VALUES ('mig18', '{users.manage}')")
        run(
            url,
            "INSERT INTO users (username, display_name, password_hash, role_id) "
            "SELECT 'mig18', 'U', 'x', id FROM roles WHERE name = 'mig18'",
        )
        command.upgrade(cfg, "head")
        assert tables(url) >= NEW_TABLES
        assert _holders(url) == {"admin"}
        assert run(url, "SELECT deleted_at FROM users WHERE username = 'mig18'") == [(None,)]
        kept = run(url, "SELECT relname FROM pg_class WHERE relpersistence = 'u' AND relkind = 'r'")
        assert {name for (name,) in kept} >= NEW_TABLES  # later migrations add theirs
        run(
            url,
            "UPDATE users SET deleted_at = now(), password_hash = NULL, is_active = false "
            "WHERE username = 'mig18'",
        )
        command.downgrade(cfg, "0017")
        assert not NEW_TABLES & tables(url) and _holders(url) == set()
        left = run(url, "SELECT is_active, password_hash FROM users WHERE username = 'mig18'")
        assert left == [(False, None)]
        command.upgrade(cfg, "head")
        assert _holders(url) == {"admin"}
    finally:
        command.upgrade(cfg, "head")
        run(url, "DELETE FROM users WHERE username = 'mig18'")
        run(url, "DELETE FROM roles WHERE name = 'mig18'")
