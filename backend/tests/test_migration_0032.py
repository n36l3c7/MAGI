"""Migration 0032: from 0031, down and up again."""

import pytest
from alembic import command
from sqlalchemy.engine import URL

from tests.conftest import alembic_config
from tests.test_migration_0009 import columns, tables

pytestmark = pytest.mark.integration


def test_0032_from_0031_and_back(test_database: URL) -> None:
    url, cfg = test_database, alembic_config()

    def there() -> list[bool]:
        return [
            "message_runs" in tables(url),
            "model_turn" in columns(url, "message_steps"),
            "found" in columns(url, "tool_calls"),
            "resumed_at" in columns(url, "messages"),
            {"parked_at", "stop_requested_at"} <= columns(url, "message_runs")
            if "message_runs" in tables(url)
            else False,
        ]

    try:
        command.downgrade(cfg, "0031")
        assert there() == [False] * 5
        command.upgrade(cfg, "0032")
        assert there() == [True] * 5
        command.downgrade(cfg, "0031")
        assert there() == [False] * 5
    finally:
        command.upgrade(cfg, "head")
