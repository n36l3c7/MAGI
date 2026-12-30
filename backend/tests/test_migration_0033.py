"""Migration 0033: from 0032, down and up again; both tables are unlogged."""

import pytest
from alembic import command
from sqlalchemy.engine import URL

from tests.conftest import alembic_config
from tests.test_migration_0009 import run, tables

pytestmark = pytest.mark.integration

NEW_TABLES = {"shared_windows", "shared_leases"}


def test_0033_from_0032_and_back(test_database: URL) -> None:
    url, cfg = test_database, alembic_config()
    try:
        command.downgrade(cfg, "0032")
        assert not NEW_TABLES & tables(url)
        command.upgrade(cfg, "head")
        assert tables(url) >= NEW_TABLES
        unlogged = run(url, "SELECT relname FROM pg_class WHERE relpersistence = 'u'")
        assert {name for (name,) in unlogged} >= NEW_TABLES
        command.downgrade(cfg, "0032")
        assert not NEW_TABLES & tables(url)
    finally:
        command.upgrade(cfg, "head")
