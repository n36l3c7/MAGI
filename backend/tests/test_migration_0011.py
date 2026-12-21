"""Migration 0011: model knowledge, grounding, feedback and evaluation tables, the new
permissions; upgrade over existing rows, downgrade, and up again."""

import pytest
from alembic import command
from sqlalchemy.engine import URL
from sqlalchemy.exc import IntegrityError

from tests.conftest import alembic_config
from tests.test_migration_0009 import columns, run, tables

pytestmark = pytest.mark.integration

NEW_TABLES = {"answer_feedback", "eval_cases", "eval_runs", "eval_results"}
NEW_PERMISSIONS = ("feedback.read", "evaluation.read", "evaluation.manage")


def _granted(url: URL) -> dict[str, set[str]]:
    rows = run(url, "SELECT name, permissions FROM roles WHERE is_system")
    return {name: set(perms) & set(NEW_PERMISSIONS) for name, perms in rows}


def _clean(url: URL) -> None:
    run(url, "DELETE FROM sessions WHERE title LIKE 'mig11-%'")
    run(url, "DELETE FROM users WHERE username LIKE 'mig11-%'")


def _session_with_answer(url: URL) -> None:
    run(
        url,
        "INSERT INTO users (username, display_name, password_hash, role_id) "
        "SELECT 'mig11-u', 'U', 'x', id FROM roles WHERE name = 'editor'",
    )
    run(
        url,
        "INSERT INTO sessions (owner_id, title, provider, model) "
        "SELECT u.id, 'mig11-s', p.id, 'm' FROM users u, providers p "
        "WHERE u.username = 'mig11-u' AND p.id = 'local'",
    )
    for seq, role in ((1, "user"), (2, "assistant")):
        run(
            url,
            "INSERT INTO messages (session_id, seq, role, content, status, created_at, "
            "updated_at) SELECT id, :q, :r, 'mig11', 'complete', now(), now() FROM sessions "
            "WHERE title = 'mig11-s'",
            q=seq,
            r=role,
        )


def test_0011_upgrade_over_rows_downgrade_and_up_again(test_database: URL) -> None:
    cfg = alembic_config()
    command.downgrade(cfg, "0010")
    try:
        assert not NEW_TABLES & tables(test_database)
        assert "model_knowledge" not in columns(test_database, "sessions")
        assert {"grounding", "model_knowledge"}.isdisjoint(columns(test_database, "messages"))
        assert all(not granted for granted in _granted(test_database).values())
        _session_with_answer(test_database)

        command.upgrade(cfg, "head")
        assert NEW_TABLES <= tables(test_database)
        # Existing sessions keep today's behaviour; existing answers have no grounding.
        assert run(
            test_database, "SELECT model_knowledge FROM sessions WHERE title = 'mig11-s'"
        ) == [(True,)]
        rows = run(
            test_database,
            "SELECT m.grounding, m.model_knowledge FROM messages m JOIN sessions s "
            "ON s.id = m.session_id WHERE s.title = 'mig11-s'",
        )
        assert rows == [(None, None), (None, None)]
        assert _granted(test_database) == {
            "admin": set(NEW_PERMISSIONS),
            "editor": {"evaluation.read"},
            "reader": set(),
        }

        # Constraints.
        with pytest.raises(IntegrityError):
            run(test_database, "UPDATE messages SET grounding = 'mostly' WHERE content = 'mig11'")
        run(
            test_database,
            "UPDATE messages SET grounding = 'partial' WHERE role = 'assistant' "
            "AND content = 'mig11'",
        )
        feedback = (
            "INSERT INTO answer_feedback (message_id, user_id, rating, reasons) "
            "SELECT m.id, u.id, :rating, :reasons FROM messages m, users u "
            "WHERE m.content = 'mig11' AND m.role = 'assistant' AND u.username = 'mig11-u'"
        )
        with pytest.raises(IntegrityError):
            run(test_database, feedback, rating="meh", reasons=[])
        with pytest.raises(IntegrityError):
            run(test_database, feedback, rating="down", reasons=["boring"])
        run(test_database, feedback, rating="down", reasons=["invented", "incomplete"])
        with pytest.raises(IntegrityError):  # one per user and answer
            run(test_database, feedback, rating="up", reasons=[])
        with pytest.raises(IntegrityError):
            run(test_database, "INSERT INTO eval_cases (question, kind) VALUES ('q', 'fuzzy')")
        case = run(
            test_database,
            "INSERT INTO eval_cases (question, kind) VALUES ('mig11 q', 'off_topic') RETURNING id",
        )[0][0]
        run_id = run(
            test_database,
            "INSERT INTO eval_runs (status, label) VALUES ('done', 'mig11') RETURNING id",
        )[0][0]
        with pytest.raises(IntegrityError):
            run(test_database, "INSERT INTO eval_runs (status) VALUES ('paused')")
        run(
            test_database,
            "INSERT INTO eval_results (run_id, case_id, position, question, kind, passed) "
            "VALUES (:r, :c, 0, 'mig11 q', 'off_topic', true)",
            r=run_id,
            c=case,
        )
        # Deleting a case keeps the result; deleting the run removes it.
        run(test_database, "DELETE FROM eval_cases WHERE id = :c", c=case)
        assert run(
            test_database, "SELECT case_id FROM eval_results WHERE run_id = :r", r=run_id
        ) == [(None,)]
        run(test_database, "DELETE FROM eval_runs WHERE id = :r", r=run_id)
        assert run(test_database, "SELECT 1 FROM eval_results WHERE run_id = :r", r=run_id) == []

        command.downgrade(cfg, "0010")
        assert not NEW_TABLES & tables(test_database)
        assert "model_knowledge" not in columns(test_database, "sessions")
        assert {"grounding", "model_knowledge"}.isdisjoint(columns(test_database, "messages"))
        assert all(not granted for granted in _granted(test_database).values())
    finally:
        command.upgrade(cfg, "head")
        command.upgrade(cfg, "head")  # idempotent
        _clean(test_database)
