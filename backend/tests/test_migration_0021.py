"""Migration 0021: over rows that exist, down and up again. Refused while an answer was
built from an attachment."""

import pytest
from alembic import command
from sqlalchemy.engine import URL

from tests.conftest import alembic_config
from tests.test_migration_0009 import columns, run, tables

pytestmark = pytest.mark.integration

NEW = {"attachments", "message_attachments", "message_attachment_provenance"}
MESSAGES = (
    "SELECT m.content, m.active, m.replaces_id IS NOT NULL FROM messages m "
    "JOIN sessions s ON s.id = m.session_id WHERE s.title = 'mig21' ORDER BY m.seq"
)
SESSION = "(SELECT id FROM sessions WHERE title = 'mig21')"


def ask(url: URL, seq: int, content: str, active: bool = True, first: int | None = None) -> None:
    for role, at in (("user", seq), ("assistant", seq + 1)):
        replaces = (
            "NULL"
            if first is None
            else f"(SELECT id FROM messages WHERE session_id = {SESSION} "  # noqa: S608
            f"AND seq = {first + at - seq})"
        )
        run(
            url,
            "INSERT INTO messages (session_id, seq, role, content, status, active, "  # noqa: S608
            "replaces_id, created_at, updated_at) "
            f"VALUES ({SESSION}, {at}, '{role}', '{content}', 'complete', {active}, {replaces}, "
            "now(), now())",
        )


def test_0021_down_and_up_again(test_database: URL) -> None:
    url, cfg = test_database, alembic_config()
    try:
        run(url, "INSERT INTO roles (name, permissions) VALUES ('mig21', '{}')")
        run(
            url,
            "INSERT INTO users (username, display_name, role_id) "
            "SELECT 'mig21', 'U', id FROM roles WHERE name = 'mig21'",
        )
        run(
            url,
            "INSERT INTO sessions (owner_id, title, provider, model) "
            "SELECT id, 'mig21', 'local', 'm' FROM users WHERE username = 'mig21'",
        )
        ask(url, 1, "one")
        ask(url, 3, "two", active=False)
        ask(url, 5, "two again", first=3)
        path = "originals/aa/bb/" + "a" * 64
        run(
            url,
            "INSERT INTO attachments (session_id, author_id, filename, media_type, kind, size, "  # noqa: S608
            "sha256, stored_path) SELECT s.id, s.owner_id, 'a', 'text/plain', 'file', 1, "
            f"'{'a' * 64}', '{path}' FROM sessions s WHERE s.title = 'mig21'",
        )
        run(
            url,
            "INSERT INTO message_attachment_provenance (message_id, attachment_id) "  # noqa: S608
            f"SELECT m.id, a.id FROM messages m, attachments a WHERE m.session_id = {SESSION} "
            "AND m.seq = 2",
        )
        with pytest.raises(RuntimeError, match="Refusing to downgrade below 0021"):
            command.downgrade(cfg, "0020")
        assert tables(url) >= NEW

        run(url, "DELETE FROM message_attachment_provenance")
        command.downgrade(cfg, "0020")
        assert not NEW & set(tables(url))
        assert not {"active", "replaces_id"} & set(columns(url, "messages"))
        assert "attachments" not in columns(url, "message_contexts")
        # The file is left to the removals, which 0020 knows.
        waiting = f"SELECT path FROM file_removals WHERE path = '{path}'"  # noqa: S608
        assert run(url, waiting) == [(path,)]

        command.upgrade(cfg, "head")
        # The variant that was active is an ordinary turn now; the other is gone.
        assert run(url, MESSAGES) == [
            ("one", True, False),
            ("one", True, False),
            ("two again", True, False),
            ("two again", True, False),
        ]
        assert columns(url, "message_contexts") >= {"attachments"}
    finally:
        command.upgrade(cfg, "head")
        run(url, "DELETE FROM file_removals")
        run(url, "DELETE FROM sessions WHERE title = 'mig21'")
        run(url, "DELETE FROM users WHERE username = 'mig21'")
        run(url, "DELETE FROM roles WHERE name = 'mig21'")
