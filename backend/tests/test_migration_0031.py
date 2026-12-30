"""Migration 0031: from 0030, down and up again."""

import pytest
from alembic import command
from sqlalchemy.engine import URL

from tests.conftest import alembic_config
from tests.test_migration_0009 import columns

pytestmark = pytest.mark.integration


def test_0031_from_0030_and_back(test_database: URL) -> None:
    url, cfg = test_database, alembic_config()
    try:
        command.downgrade(cfg, "0030")
        assert "result_view" not in columns(url, "tool_calls")
        command.upgrade(cfg, "head")
        assert "result_view" in columns(url, "tool_calls")
        command.downgrade(cfg, "0030")
        assert "result_view" not in columns(url, "tool_calls")
    finally:
        command.upgrade(cfg, "head")
