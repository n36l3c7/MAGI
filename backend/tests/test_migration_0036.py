"""Migration 0036: from 0035, down and up again; what is new is dropped on the way down."""

import pytest
from alembic import command
from sqlalchemy.engine import URL

from tests.conftest import alembic_config
from tests.test_migration_0009 import run, tables

pytestmark = pytest.mark.integration

TABLE = "user_restore_requests"
KIND = "user_restore.requested"
NOTE = "INSERT INTO notifications (user_id, kind) VALUES (:u, :k)"


def test_0036_from_0035_and_back(test_database: URL) -> None:
    url, cfg = test_database, alembic_config()
    user = "aaaaaaaa-0000-4000-8000-000000000036"
    try:
        run(
            url,
            "INSERT INTO users (id, username, display_name, role_id) "
            "SELECT :u, 'm36', 'M', id FROM roles WHERE name = 'reader'",
            u=user,
        )
        for kind in (KIND, "provider.model_without_tools"):
            run(url, NOTE, u=user, k=kind)
        run(
            url,
            "INSERT INTO instance_settings (key, value) "
            "VALUES ('user_restore_second_approver', 'false')",
        )
        command.downgrade(cfg, "0035")
        assert TABLE not in tables(url)
        kinds = [
            r[0] for r in run(url, "SELECT kind FROM notifications WHERE user_id = :u", u=user)
        ]
        assert kinds == ["provider.model_without_tools"]
        assert not run(
            url, "SELECT 1 FROM instance_settings WHERE key = 'user_restore_second_approver'"
        )
        command.upgrade(cfg, "head")
        assert TABLE in tables(url)
        run(url, NOTE, u=user, k=KIND)
    finally:
        command.upgrade(cfg, "head")
        run(url, "DELETE FROM users WHERE id = :u", u=user)
