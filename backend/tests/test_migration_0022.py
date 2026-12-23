"""Migration 0022: over rows that exist, down to 0021 and up again. (From zero is how the
test database is built.)"""

import pytest
from alembic import command
from sqlalchemy.engine import URL

from tests.conftest import alembic_config
from tests.test_migration_0009 import columns, run, tables

pytestmark = pytest.mark.integration

NEW = {"model_settings", "session_labels", "session_label_links", "session_pins"}
SESSION = "(SELECT id FROM sessions WHERE title = 'mig22')"
GROUNDING = f"SELECT grounding FROM messages WHERE session_id = {SESSION}"  # noqa: S608


def test_0022_down_and_up_again(test_database: URL) -> None:
    url, cfg = test_database, alembic_config()
    try:
        run(url, "INSERT INTO roles (name, permissions) VALUES ('mig22', '{}')")
        run(
            url,
            "INSERT INTO users (username, display_name, role_id, personal_instructions) "
            "SELECT 'mig22', 'U', id, 'short' FROM roles WHERE name = 'mig22'",
        )
        run(
            url,
            "INSERT INTO sessions (owner_id, title, provider, model) "
            "SELECT id, 'mig22', 'local', 'm' FROM users WHERE username = 'mig22'",
        )
        run(
            url,
            "INSERT INTO messages (session_id, seq, role, content, status, grounding, "  # noqa: S608
            f"created_at, updated_at) VALUES ({SESSION}, 1, 'assistant', 'a', 'complete', "
            "'attachments', now(), now())",
        )
        command.downgrade(cfg, "0021")
        assert not NEW & set(tables(url))
        assert not {"answer_language", "personal_instructions"} & set(columns(url, "users"))
        assert not {"answer_language", "reasoning"} & set(columns(url, "sessions"))
        assert "reasoning_tokens" not in columns(url, "messages")
        assert "reasoning_tokens" not in columns(url, "usage_events")
        assert run(url, GROUNDING) == [("none",)]

        command.upgrade(cfg, "head")
        assert NEW <= set(tables(url))
        assert run(url, GROUNDING) == [("none",)]
        sessions = run(url, "SELECT reasoning, answer_language FROM sessions WHERE title='mig22'")
        assert sessions == [(False, None)]
        users = run(url, "SELECT personal_instructions FROM users WHERE username = 'mig22'")
        assert users == [("",)]
    finally:
        command.upgrade(cfg, "head")
        run(url, f"DELETE FROM messages WHERE session_id = {SESSION}")  # noqa: S608
        run(url, "DELETE FROM sessions WHERE title = 'mig22'")
        run(url, "DELETE FROM users WHERE username = 'mig22'")
        run(url, "DELETE FROM roles WHERE name = 'mig22'")
