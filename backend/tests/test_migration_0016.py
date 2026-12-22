"""Migration 0016: existing rows keep their meaning, downgrade drops what is new without
losing usage, and it applies again."""

import pytest
from alembic import command
from sqlalchemy.engine import URL
from sqlalchemy.exc import IntegrityError

from tests.conftest import alembic_config
from tests.test_migration_0009 import columns, run, tables

pytestmark = pytest.mark.integration

NEW_TABLES = {"session_summaries", "session_summary_answers"}
NEW_COLUMNS = {
    "eval_cases": {"expected_facts", "expected_answer_notes"},
    "eval_runs": {"mode", "model", "judge_provider", "judge_model"},
    "eval_results": {
        "answer",
        "answer_error",
        "judge_status",
        "faithfulness",
        "faithfulness_reason",
        "coverage",
        "coverage_reason",
        "answer_document_ids",
    },
    "usage_events": {"purpose"},
    "message_contexts": {"summary_id"},
    "messages": {"suggestions"},
    "sessions": {"suggestions_enabled"},
}


def _present(url: URL) -> dict[str, set[str]]:
    return {t: NEW_COLUMNS[t] & columns(url, t) for t in NEW_COLUMNS}


def _clean(url: URL) -> None:
    run(url, "DELETE FROM sessions WHERE title = 'mig16'")
    run(url, "DELETE FROM usage_events WHERE model = 'mig16'")
    run(url, "DELETE FROM eval_runs WHERE label = 'mig16'")
    run(url, "DELETE FROM eval_cases WHERE question = 'mig16'")
    run(url, "DELETE FROM users WHERE username = 'mig16'")
    run(url, "DELETE FROM instance_settings WHERE key IN ('rerank_enabled', 'currency')")


def test_0016_over_existing_rows_down_and_up_again(test_database: URL) -> None:
    url, cfg = test_database, alembic_config()
    command.downgrade(cfg, "0015")
    try:
        assert not NEW_TABLES & tables(url) and not any(_present(url).values())
        run(
            url,
            "INSERT INTO users (username, display_name, password_hash, role_id) "
            "SELECT 'mig16', 'U', 'x', id FROM roles WHERE name = 'editor'",
        )
        run(
            url,
            "INSERT INTO sessions (owner_id, title, provider, model) "
            "SELECT id, 'mig16', 'local', 'm' FROM users WHERE username = 'mig16'",
        )
        run(
            url,
            "INSERT INTO messages (session_id, seq, role, content, status, created_at, "
            "updated_at) SELECT id, 1, 'assistant', 'a', 'complete', now(), now() "
            "FROM sessions WHERE title = 'mig16'",
        )
        run(
            url,
            "INSERT INTO usage_events (provider_id, model, input_tokens, output_tokens, "
            "created_at) VALUES ('local', 'mig16', 5, 6, now())",
        )
        run(url, "INSERT INTO eval_cases (question, kind) VALUES ('mig16', 'off_topic')")
        run(
            url,
            "INSERT INTO eval_runs (label, status, started_at) VALUES ('mig16', 'done', now())",
        )

        command.upgrade(cfg, "head")
        assert tables(url) >= NEW_TABLES and _present(url) == NEW_COLUMNS
        assert run(url, "SELECT purpose FROM usage_events WHERE model = 'mig16'")[0][0] == "answer"
        assert run(url, "SELECT mode, model FROM eval_runs WHERE label = 'mig16'")[0] == (
            "retrieval",
            None,
        )
        assert (
            run(url, "SELECT expected_facts FROM eval_cases WHERE question = 'mig16'")[0][0] == []
        )
        assert run(
            url,
            "SELECT s.suggestions_enabled, m.suggestions FROM sessions s "
            "JOIN messages m ON m.session_id = s.id WHERE s.title = 'mig16'",
        )[0] == (True, [])
        for sql in (
            "UPDATE usage_events SET purpose = 'fun' WHERE model = 'mig16'",
            "UPDATE eval_runs SET mode = 'fun' WHERE label = 'mig16'",
            "INSERT INTO eval_results (run_id, question, kind, retrieved, passed, faithfulness) "
            "SELECT id, 'q', 'exact', '[]', true, 1.5 FROM eval_runs WHERE label = 'mig16'",
            "INSERT INTO eval_results (run_id, question, kind, retrieved, passed, judge_status) "
            "SELECT id, 'q', 'exact', '[]', true, 'fun' FROM eval_runs WHERE label = 'mig16'",
        ):
            with pytest.raises(IntegrityError):
                run(url, sql)

        run(url, "UPDATE eval_runs SET status = 'stopped_budget' WHERE label = 'mig16'")
        run(url, "UPDATE usage_events SET purpose = 'judge' WHERE model = 'mig16'")
        run(
            url,
            "INSERT INTO instance_settings (key, value) VALUES ('rerank_enabled', 'true'), "
            "('currency', '\"EUR\"')",
        )
        run(
            url,
            "INSERT INTO session_summaries (session_id, up_to_message_id, up_to_seq, text, "
            "provider, model) SELECT session_id, m.id, 1, 't', 'local', 'm' FROM messages m "
            "JOIN sessions s ON s.id = m.session_id WHERE s.title = 'mig16'",
        )
        command.downgrade(cfg, "0015")
        assert not NEW_TABLES & tables(url) and not any(_present(url).values())
        assert run(url, "SELECT status, error FROM eval_runs WHERE label = 'mig16'")[0] == (
            "failed",
            "budget_exceeded",
        )
        assert run(url, "SELECT input_tokens FROM usage_events WHERE model = 'mig16'")[0][0] == 5
        kept = run(url, "SELECT key FROM instance_settings")
        assert [r[0] for r in kept] == ["currency"]
    finally:
        command.upgrade(cfg, "head")
        _clean(url)
    assert _present(url) == NEW_COLUMNS
