"""Migrations 0023 and 0024: over rows that exist, down and up again. Refused
while a removed attachment or an answer run by somebody else exists."""

import pytest
from alembic import command
from sqlalchemy.engine import URL

from tests.conftest import alembic_config
from tests.test_migration_0009 import columns, run

pytestmark = pytest.mark.integration

SESSION = "(SELECT id FROM sessions WHERE title = 'mig23')"
OWNER = "(SELECT id FROM users WHERE username = 'mig23')"
ATTACHMENT = f"UPDATE attachments SET %s WHERE session_id = {SESSION}"  # noqa: S608
NEW = {"tlp_marked", "tlp_raised", "removed_at"}


def test_0023_down_and_up_again(test_database: URL) -> None:
    url, cfg = test_database, alembic_config()
    path = "originals/cc/dd/" + "c" * 64
    try:
        run(url, "INSERT INTO roles (name, permissions) VALUES ('mig23', '{}')")
        run(
            url,
            "INSERT INTO users (username, display_name, role_id) "
            "SELECT 'mig23', 'U', id FROM roles WHERE name = 'mig23'",
        )
        run(
            url,
            "INSERT INTO sessions (owner_id, title, provider, model) "  # noqa: S608
            f"VALUES ({OWNER}, 'mig23', 'local', 'm')",
        )
        run(
            url,
            "INSERT INTO messages (session_id, seq, role, content, status, created_at, "  # noqa: S608
            f"updated_at) VALUES ({SESSION}, 1, 'assistant', 'a', 'complete', now(), now())",
        )
        run(
            url,
            "INSERT INTO attachments (session_id, author_id, filename, media_type, kind, size, "  # noqa: S608
            f"sha256, stored_path) VALUES ({SESSION}, {OWNER}, 'a', 'text/plain', 'file', 1, "
            f"'{'c' * 64}', '{path}')",
        )
        run(url, f"UPDATE messages SET run_by_id = {OWNER} WHERE session_id = {SESSION}")  # noqa: S608
        with pytest.raises(RuntimeError, match="Refusing to downgrade below 0023"):
            command.downgrade(cfg, "0022")
        run(url, f"UPDATE messages SET run_by_id = NULL WHERE session_id = {SESSION}")  # noqa: S608
        # A row is whole, or removed and empty: never half of each.
        with pytest.raises(Exception, match="ck_attachments_removed"):
            run(url, ATTACHMENT % "removed_at = now()")
        with pytest.raises(Exception, match="ck_attachments_removed"):
            run(url, ATTACHMENT % "stored_path = NULL")
        run(url, ATTACHMENT % "removed_at = now(), stored_path = NULL, sha256 = NULL")
        with pytest.raises(RuntimeError, match="Refusing to downgrade below 0023"):
            command.downgrade(cfg, "0022")
        assert columns(url, "attachments") >= NEW
        whole = f"removed_at = NULL, stored_path = '{path}', sha256 = '{'c' * 64}'"
        run(url, ATTACHMENT % whole)

        command.downgrade(cfg, "0022")
        assert not NEW & set(columns(url, "attachments"))
        assert "status" not in columns(url, "message_attachments")
        assert "run_by_id" not in columns(url, "messages")

        command.upgrade(cfg, "head")
        kept = f"SELECT tlp_marked, tlp_raised, removed_at, stored_path FROM attachments WHERE session_id = {SESSION}"  # noqa: S608, E501
        assert run(url, kept) == [(None, False, None, path)]
    finally:
        command.upgrade(cfg, "head")
        run(url, "DELETE FROM sessions WHERE title = 'mig23'")
        run(url, "DELETE FROM users WHERE username = 'mig23'")
        run(url, "DELETE FROM roles WHERE name = 'mig23'")


def test_0024_keeps_the_calls_that_verified_a_model(test_database: URL) -> None:
    url, cfg = test_database, alembic_config()
    event = "SELECT purpose FROM usage_events WHERE model = 'mig24'"
    try:
        run(
            url,
            "INSERT INTO usage_events (provider_id, model, input_tokens, purpose, created_at) "
            "VALUES ('local', 'mig24', 1, 'model_check', now())",
        )
        command.downgrade(cfg, "0023")
        assert run(url, event) == [("answer",)]
        with pytest.raises(Exception, match="ck_usage_events_purpose"):
            run(url, "UPDATE usage_events SET purpose = 'model_check' WHERE model = 'mig24'")
        command.upgrade(cfg, "head")
        run(url, "UPDATE usage_events SET purpose = 'model_check' WHERE model = 'mig24'")
    finally:
        command.upgrade(cfg, "head")
        run(url, "DELETE FROM usage_events WHERE model = 'mig24'")
