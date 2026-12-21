"""Migration 0012: the search column over existing messages (backfill), its indexes, the
notification tables; upgrade over existing rows, downgrade, and up again."""

import pytest
from alembic import command
from sqlalchemy.engine import URL
from sqlalchemy.exc import IntegrityError

from tests.conftest import alembic_config
from tests.test_migration_0009 import columns, run, tables

pytestmark = pytest.mark.integration

NEW_TABLES = {"notifications", "notification_preferences"}
NEW_INDEXES = {"ix_messages_tsv", "ix_messages_content_trgm"}
FK_INDEXES = {
    f"ix_notifications_{c}" for c in ("session_id", "message_id", "document_id", "run_id")
}


def _indexes(url: URL, table: str = "messages") -> set[str]:
    rows = run(url, "SELECT indexname FROM pg_indexes WHERE tablename = :t", t=table)
    return {r[0] for r in rows}


def _clean(url: URL) -> None:
    run(url, "DELETE FROM sessions WHERE title LIKE 'mig12-%'")
    run(url, "DELETE FROM users WHERE username LIKE 'mig12-%'")


def _session_with_messages(url: URL) -> None:
    run(
        url,
        "INSERT INTO users (username, display_name, password_hash, role_id) "
        "SELECT 'mig12-u', 'U', 'x', id FROM roles WHERE name = 'editor'",
    )
    run(
        url,
        "INSERT INTO sessions (owner_id, title, provider, model) "
        "SELECT u.id, 'mig12-s', p.id, 'm' FROM users u, providers p "
        "WHERE u.username = 'mig12-u' AND p.id = 'local'",
    )
    for seq, role, content in (
        (1, "user", "Come rilevare gli attacchi verso 198.51.100.23?"),
        (2, "assistant", "Detections of lateral movements mig12"),
    ):
        run(
            url,
            "INSERT INTO messages (session_id, seq, role, content, status, created_at, "
            "updated_at) SELECT id, :q, CAST(:r AS varchar), :c, 'complete', now(), now() "
            "FROM sessions WHERE title = 'mig12-s'",
            q=seq,
            r=role,
            c=content,
        )


def _matches(url: URL, config: str, word: str) -> int:
    rows = run(
        url,
        "SELECT count(*) FROM messages m JOIN sessions s ON s.id = m.session_id "
        "WHERE s.title = 'mig12-s' AND m.tsv @@ plainto_tsquery(CAST(:cfg AS regconfig), :w)",
        cfg=config,
        w=word,
    )
    return int(rows[0][0])


def test_0012_backfills_existing_messages_downgrade_and_up_again(test_database: URL) -> None:
    cfg = alembic_config()
    command.downgrade(cfg, "0011")
    try:
        assert not NEW_TABLES & tables(test_database)
        assert "tsv" not in columns(test_database, "messages")
        assert not NEW_INDEXES & _indexes(test_database)
        _session_with_messages(test_database)

        command.upgrade(cfg, "head")
        assert NEW_TABLES <= tables(test_database)
        assert NEW_INDEXES <= _indexes(test_database)
        # Existing rows got their words, stemmed in Italian and in English.
        assert _matches(test_database, "italian", "attacco") == 1
        assert _matches(test_database, "english", "movement") == 1
        assert FK_INDEXES <= _indexes(test_database, "notifications")
        # Streaming answers get no vector until they end; then they do.
        run(
            test_database,
            "INSERT INTO messages (session_id, seq, role, content, status, created_at, "
            "updated_at) SELECT id, 3, 'assistant', 'partial streamword', 'streaming', now(), "
            "now() FROM sessions WHERE title = 'mig12-s'",
        )
        assert _matches(test_database, "simple", "streamword") == 0
        run(
            test_database,
            "UPDATE messages SET content = 'final streamword' WHERE content LIKE 'partial%'",
        )
        assert _matches(test_database, "simple", "streamword") == 0
        run(test_database, "UPDATE messages SET status = 'complete' WHERE content LIKE 'final%'")
        assert _matches(test_database, "simple", "streamword") == 1
        # A text beyond the tsvector limit is stored; only its start is indexed.
        run(
            test_database,
            "INSERT INTO messages (session_id, seq, role, content, status, created_at, "
            "updated_at) SELECT id, 4, 'user', 'hugestart ' || repeat(md5(g::text) || ' ', "
            "100000), 'complete', now(), now() FROM sessions, generate_series(1, 1) g "
            "WHERE title = 'mig12-s'",
        )
        assert _matches(test_database, "simple", "hugestart") == 1
        # New and changed rows too (the trigger).
        run(
            test_database,
            "UPDATE messages SET content = 'phishing campaign' WHERE content LIKE '%mig12'",
        )
        assert _matches(test_database, "english", "campaigns") == 1
        assert _matches(test_database, "english", "movement") == 0

        # Constraints of the notification tables.
        with pytest.raises(IntegrityError):
            run(
                test_database,
                "INSERT INTO notifications (user_id, kind) "
                "SELECT id, 'spam' FROM users WHERE username = 'mig12-u'",
            )
        run(
            test_database,
            "INSERT INTO notifications (user_id, kind, session_id) "
            "SELECT u.id, 'session.invited', s.id FROM users u, sessions s "
            "WHERE u.username = 'mig12-u' AND s.title = 'mig12-s'",
        )
        run(
            test_database,
            "INSERT INTO notification_preferences (user_id, kind, enabled) "
            "SELECT id, 'provider.down', false FROM users WHERE username = 'mig12-u'",
        )
        with pytest.raises(IntegrityError):
            run(
                test_database,
                "INSERT INTO notification_preferences (user_id, kind, enabled) "
                "SELECT id, 'provider.down', true FROM users WHERE username = 'mig12-u'",
            )
        assert run(test_database, "SELECT data FROM notifications") == [({},)]
        # Deleting the session removes its notifications.
        run(test_database, "DELETE FROM sessions WHERE title = 'mig12-s'")
        assert run(test_database, "SELECT count(*) FROM notifications") == [(0,)]

        command.downgrade(cfg, "0011")
        assert not NEW_TABLES & tables(test_database)
        assert "tsv" not in columns(test_database, "messages")
        assert not NEW_INDEXES & _indexes(test_database)
        command.upgrade(cfg, "head")
        assert NEW_TABLES <= tables(test_database)
        assert "tsv" in columns(test_database, "messages")
    finally:
        command.upgrade(cfg, "head")
        _clean(test_database)
