"""Migration 0028: from 0027 over rows that exist, down and up again; the new permissions
reach the default roles that should have them, and only those."""

import uuid

import pytest
from alembic import command
from sqlalchemy.engine import URL

from tests.conftest import alembic_config
from tests.test_migration_0009 import columns, run, tables

pytestmark = pytest.mark.integration

USER = uuid.UUID(int=2800)
NEW = {
    "integrations",
    "integration_snapshots",
    "integration_accounts",
    "integration_sessions",
    "integration_runs",
}
HOLDERS = "SELECT name FROM roles WHERE :p = ANY(permissions) ORDER BY name"


def _clean(url: URL) -> None:
    command.upgrade(alembic_config(), "head")
    run(url, "DELETE FROM integrations")
    run(url, "DELETE FROM users WHERE id = :u", u=USER)
    run(url, "DELETE FROM roles WHERE name IN ('mig28', 'mig28m')")


def test_0028_from_0027_and_back(test_database: URL) -> None:
    url, cfg = test_database, alembic_config()
    try:
        command.downgrade(cfg, "0027")
        assert not NEW & set(tables(url)) and "web_url" not in columns(url, "tool_calls")
        assert run(url, HOLDERS, p="integrations.manage") == []
        run(url, "INSERT INTO roles (name, permissions) VALUES ('mig28', '{sessions.use}')")
        run(url, "INSERT INTO roles (name, permissions) VALUES ('mig28m', '{users.manage}')")
        run(
            url,
            "INSERT INTO users (id, username, display_name, role_id) "
            "SELECT :u, 'mig28', 'U', id FROM roles WHERE name = 'mig28'",
            u=USER,
        )
        kept = "INSERT INTO notifications (user_id, kind) VALUES (:u, 'session.invited')"
        run(url, kept, u=USER)
        command.upgrade(cfg, "head")
        assert set(tables(url)) >= NEW and "web_url" in columns(url, "tool_calls")
        assert run(url, HOLDERS, p="integrations.nik.use") == [
            ("admin",),
            ("editor",),
            ("mig28m",),
        ]
        for permission in ("manage", "nik.write", "nik.sessions", "nik.sessions.follow"):
            held = run(url, HOLDERS, p=f"integrations.{permission}")
            assert held == [("admin",), ("mig28m",)], permission
        run(url, "INSERT INTO notifications (user_id, kind) VALUES (:u, 'run.finished')", u=USER)
        off = "INSERT INTO notification_preferences (user_id, kind, enabled) VALUES (:u, :k, false)"
        run(url, off, u=USER, k="run.answer_wanted")
        run(url, off, u=USER, k="session.team_shared")
        run(url, "INSERT INTO integrations (kind, base_url) VALUES ('nik', 'https://nik.test')")

        command.downgrade(cfg, "0027")
        assert not NEW & set(tables(url))
        assert run(url, "SELECT kind FROM notifications WHERE user_id = :u", u=USER) == [
            ("session.invited",)
        ]
        assert run(url, "SELECT kind FROM notification_preferences WHERE user_id = :u", u=USER) == [
            ("session.team_shared",)
        ]
        assert run(url, HOLDERS, p="integrations.nik.use") == []
        command.upgrade(cfg, "head")
        assert set(tables(url)) >= NEW
        assert run(url, "SELECT count(*) FROM integrations") == [(0,)]
    finally:
        _clean(url)
