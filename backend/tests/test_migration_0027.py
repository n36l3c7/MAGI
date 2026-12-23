"""Migration 0027: over rows that exist, from 0026, down and up again. The new permissions
reach the default roles that should have them, and only those."""

import uuid

import pytest
from alembic import command
from sqlalchemy.engine import URL

from tests.conftest import alembic_config
from tests.test_migration_0009 import columns, run, tables

pytestmark = pytest.mark.integration

USER, CHAT, QUESTION, ANSWER, CALL = (uuid.UUID(int=2700 + i) for i in range(5))
NEW = {
    "message_steps",
    "tool_calls",
    "tool_call_documents",
    "message_tool_provenance",
    "tool_settings",
    "session_tool_approvals",
    "session_verdicts",
}


def _arrange(url: URL) -> None:
    run(url, "INSERT INTO roles (name, permissions) VALUES ('mig27', '{sessions.use}')")
    run(
        url,
        "INSERT INTO users (id, username, display_name, role_id) "
        "SELECT :u, 'mig27', 'U', id FROM roles WHERE name = 'mig27'",
        u=USER,
    )
    run(
        url,
        "INSERT INTO sessions (id, owner_id, title, provider, model) "
        "VALUES (:s, :u, 'mig27', 'local', 'm')",
        s=CHAT,
        u=USER,
    )
    for mid, seq, role in ((QUESTION, 1, "user"), (ANSWER, 2, "assistant")):
        run(
            url,
            "INSERT INTO messages (id, session_id, seq, role, content, status, created_at, "
            "updated_at) VALUES (:m, :s, :n, :r, 'x', 'complete', now(), now())",
            m=mid,
            s=CHAT,
            n=seq,
            r=role,
        )


def _clean(url: URL) -> None:
    command.upgrade(alembic_config(), "head")
    run(url, "DELETE FROM sessions WHERE id = :s", s=CHAT)
    run(url, "DELETE FROM users WHERE id = :u", u=USER)
    run(url, "DELETE FROM roles WHERE name = 'mig27'")


def test_0027_from_0026_and_back(test_database: URL) -> None:
    url, cfg = test_database, alembic_config()
    try:
        command.downgrade(cfg, "0026")
        assert not NEW & set(tables(url)) and "autonomy" not in columns(url, "sessions")
        held = "SELECT name FROM roles WHERE 'sessions.tools.approve' = ANY(permissions)"
        assert run(url, held) == []
        _arrange(url)
        command.upgrade(cfg, "head")
        assert set(tables(url)) >= NEW
        # Sessions that were there do not go on by themselves; old answers have no steps.
        assert run(url, "SELECT autonomy FROM sessions WHERE id = :s", s=CHAT) == [(False,)]
        assert run(url, "SELECT tools, limit_reached FROM messages WHERE id = :m", m=ANSWER) == [
            (None, None)
        ]
        for permission in ("sessions.autonomy", "sessions.tools.approve"):
            rows = run(
                url,
                "SELECT name FROM roles WHERE is_system AND :p = ANY(permissions) ORDER BY name",
                p=permission,
            )
            assert "editor" in {r[0] for r in rows} and "reader" not in {r[0] for r in rows}
        assert run(url, "SELECT permissions FROM roles WHERE name = 'mig27'") == [
            (["sessions.use"],)
        ]
        # A deleted session takes its steps and calls along.
        run(
            url,
            "INSERT INTO message_steps (message_id, step, status, text, started_at) "
            "VALUES (:m, 1, 'complete', '', now())",
            m=ANSWER,
        )
        run(url, "DELETE FROM sessions WHERE id = :s", s=CHAT)
        assert run(url, "SELECT count(*) FROM message_steps WHERE message_id = :m", m=ANSWER) == [
            (0,)
        ]
    finally:
        _clean(url)
