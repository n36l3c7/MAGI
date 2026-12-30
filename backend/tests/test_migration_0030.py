"""Migration 0030: from 0029 over a session that exists, down and up again."""

import pytest
from alembic import command
from sqlalchemy.engine import URL
from sqlalchemy.exc import IntegrityError

from tests.conftest import alembic_config
from tests.test_migration_0009 import columns, run
from tests.test_migration_0027 import _arrange, _clean

pytestmark = pytest.mark.integration

LIMIT = "UPDATE sessions SET step_limit = :n"


def test_0030_from_0029_and_back(test_database: URL) -> None:
    url, cfg = test_database, alembic_config()
    try:
        command.downgrade(cfg, "0029")
        assert "step_limit" not in columns(url, "sessions")
        _arrange(url)

        command.upgrade(cfg, "head")
        assert run(url, "SELECT DISTINCT step_limit FROM sessions") == [(None,)]
        run(url, LIMIT, n=500)
        for wrong in (1, 501):
            with pytest.raises(IntegrityError):
                run(url, LIMIT, n=wrong)

        command.downgrade(cfg, "0029")
        assert "step_limit" not in columns(url, "sessions")
    finally:
        command.upgrade(cfg, "head")
        _clean(url)
