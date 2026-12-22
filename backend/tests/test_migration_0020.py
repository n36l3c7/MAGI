"""Migration 0020 (and the tombstones of 0018): over rows that exist, down and up again. An
account deleted before a downgrade is a deleted one after the next upgrade; a deactivated
one is not."""

import uuid

import pytest
from alembic import command
from sqlalchemy.engine import URL

from tests.conftest import alembic_config
from tests.test_migration_0009 import columns, run, tables

pytestmark = pytest.mark.integration

GONE = uuid.UUID(int=20)
# One thing away from a tombstone each.
ALIKE = {
    "mig20-name": "display_name = 'Deleted user', is_active = false, password_hash = NULL",
    "mig20-off": "is_active = false, password_hash = NULL",
}


def test_0020_down_and_up_again_with_a_tombstone(test_database: URL) -> None:
    url, cfg = test_database, alembic_config()
    try:
        run(url, "INSERT INTO roles (name, permissions) VALUES ('mig20', '{}')")
        run(
            url,
            "INSERT INTO users (id, username, display_name, is_active, role_id, deleted_at) "  # noqa: S608
            f"SELECT '{GONE}', 'deleted-{GONE}', 'Deleted user', false, id, now() "
            "FROM roles WHERE name = 'mig20'",
        )
        for name, state in ALIKE.items():
            run(
                url,
                "INSERT INTO users (username, display_name, password_hash, role_id) "  # noqa: S608
                f"SELECT '{name}', 'U', 'x', id FROM roles WHERE name = 'mig20'",
            )
            run(url, f"UPDATE users SET {state} WHERE username = '{name}'")  # noqa: S608
        run(
            url,
            "INSERT INTO notifications (user_id, kind) "
            "SELECT id, 'session.owner_changed' FROM users WHERE username = 'mig20-off'",
        )
        command.downgrade(cfg, "0019")
        assert "file_removals" not in tables(url)
        assert not {"owner_transferred_at", "acknowledged_author_ids"} & columns(url, "sessions")
        told = "SELECT count(*) FROM notifications WHERE kind = 'session.owner_changed'"
        assert run(url, told) == [(0,)]
        command.downgrade(cfg, "0017")
        assert "deleted_at" not in columns(url, "users")
        command.upgrade(cfg, "head")
        assert "file_removals" in tables(url)
        assert columns(url, "sessions") >= {"owner_transferred_at", "acknowledged_author_ids"}
        found = run(
            url,
            "SELECT username FROM users u JOIN roles r ON r.id = u.role_id "
            "WHERE r.name = 'mig20' AND deleted_at IS NOT NULL",
        )
        assert found == [(f"deleted-{GONE}",)]
    finally:
        command.upgrade(cfg, "head")
        run(url, "DELETE FROM users WHERE role_id IN (SELECT id FROM roles WHERE name = 'mig20')")
        run(url, "DELETE FROM roles WHERE name = 'mig20'")


@pytest.mark.parametrize(("moved", "at"), [(True, "now()"), (False, "NULL")])
def test_0020_is_not_undone_while_a_session_outlives_its_owner(
    test_database: URL, moved: bool, at: str
) -> None:
    """Transferred or archived. Up again, its owner would count as having accepted
    what they never did."""
    url, cfg = test_database, alembic_config()
    # An earlier test may have left sessions of its own.
    kept = (
        "SELECT owner_transferred_at IS NOT NULL, acknowledged_author_ids FROM sessions "
        "WHERE title = 'mig20'"
    )
    try:
        run(url, "INSERT INTO roles (name, permissions) VALUES ('mig20', '{}')")
        run(
            url,
            "INSERT INTO users (username, display_name, role_id) "
            "SELECT 'mig20-heir', 'U', id FROM roles WHERE name = 'mig20'",
        )
        run(
            url,
            "INSERT INTO sessions (owner_id, title, provider, model, owner_transferred_at, "  # noqa: S608
            f"acknowledged_author_ids) SELECT id, 'mig20', 'local', 'm', {at}, '{{}}' FROM users "
            "WHERE username = 'mig20-heir'",
        )
        with pytest.raises(RuntimeError, match="Refusing to downgrade below 0020"):
            command.downgrade(cfg, "0019")
        assert run(url, kept) == [(moved, [])]
        assert "file_removals" in tables(url)
        run(url, "DELETE FROM sessions WHERE title = 'mig20'")
        command.downgrade(cfg, "0019")
        assert "file_removals" not in tables(url)
    finally:
        command.upgrade(cfg, "head")
        run(url, "DELETE FROM sessions WHERE title = 'mig20'")
        run(url, "DELETE FROM users WHERE role_id IN (SELECT id FROM roles WHERE name = 'mig20')")
        run(url, "DELETE FROM roles WHERE name = 'mig20'")
