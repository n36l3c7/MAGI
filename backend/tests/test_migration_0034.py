"""Migration 0034: from 0033, down and up again; the e-mail switch is off by default."""

import pytest
from alembic import command
from sqlalchemy.engine import URL

from tests.conftest import alembic_config
from tests.test_migration_0009 import run, tables

pytestmark = pytest.mark.integration

NEW_TABLES = {"mail_settings", "mail_outbox", "password_recoveries"}
EMAIL_COLUMN = (
    "SELECT column_default FROM information_schema.columns "
    "WHERE table_name = 'notification_preferences' AND column_name = 'email'"
)


def test_0034_from_0033_and_back(test_database: URL) -> None:
    url, cfg = test_database, alembic_config()
    try:
        command.downgrade(cfg, "0033")
        assert not NEW_TABLES & tables(url)
        assert run(url, EMAIL_COLUMN) == []
        command.upgrade(cfg, "head")
        assert tables(url) >= NEW_TABLES
        assert [tuple(r) for r in run(url, EMAIL_COLUMN)] == [("false",)]
        command.downgrade(cfg, "0033")
        assert not NEW_TABLES & tables(url)
    finally:
        command.upgrade(cfg, "head")
