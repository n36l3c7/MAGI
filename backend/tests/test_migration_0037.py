"""Migration 0037: settings of tools get a definition, unknown for those there are."""

import pytest
from alembic import command
from sqlalchemy.engine import URL

from tests.conftest import alembic_config
from tests.test_migration_0009 import run

pytestmark = pytest.mark.integration


def test_0037_from_0036_and_back(test_database: URL) -> None:
    url, cfg = test_database, alembic_config()
    read = "SELECT * FROM tool_settings WHERE name = 'nik__m37'"
    try:
        command.downgrade(cfg, "0036")
        run(url, "INSERT INTO tool_settings (name, enabled) VALUES ('nik__m37', true)")
        assert "definition" not in run(url, read)[0]._mapping
        command.upgrade(cfg, "0037")
        (row,) = run(url, read)
        assert (row.enabled, row.needs_review, row.definition) == (True, False, None)
        command.downgrade(cfg, "0036")
        assert run(url, read)[0].enabled is True
    finally:
        command.upgrade(cfg, "head")
        run(url, "DELETE FROM tool_settings WHERE name = 'nik__m37'")
