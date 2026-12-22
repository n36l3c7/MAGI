"""Migration 0019: both columns come and go, over rows that exist."""

import pytest
from alembic import command

from tests.conftest import alembic_config
from tests.test_migration_0009 import columns, run

pytestmark = pytest.mark.integration


def test_0019_over_existing_rows_down_and_up_again(test_database) -> None:  # type: ignore[no-untyped-def]
    url, cfg = test_database, alembic_config()
    command.downgrade(cfg, "0018")
    try:
        assert "steps" not in columns(url, "eval_runs")
        assert "connections" not in columns(url, "api_instances")
        run(
            url,
            "INSERT INTO eval_runs (label, status, mode, started_at) "
            "VALUES ('mig19', 'done', 'retrieval', now())",
        )
        run(url, "INSERT INTO api_instances (id) VALUES (gen_random_uuid())")
        command.upgrade(cfg, "head")
        assert run(url, "SELECT steps FROM eval_runs WHERE label = 'mig19'") == [(None,)]
        assert run(url, "SELECT connections FROM api_instances") == [(0,)]
        command.downgrade(cfg, "0018")
        assert "steps" not in columns(url, "eval_runs")
    finally:
        command.upgrade(cfg, "head")
        run(url, "DELETE FROM eval_runs WHERE label = 'mig19'")
        run(url, "DELETE FROM api_instances")
