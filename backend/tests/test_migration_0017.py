"""Migration 0017: what is new is empty for existing rows, permissions reach the roles that
need them to keep working, downgrade drops everything new and it applies again."""

import pytest
from alembic import command
from sqlalchemy.engine import URL
from sqlalchemy.exc import IntegrityError

from tests.conftest import alembic_config
from tests.test_migration_0009 import columns, run, tables

pytestmark = pytest.mark.integration

NEW_TABLES = {"document_comments", "share_requests", "session_templates"}
NEW_COLUMNS = {
    "sessions": {"instructions", "template_id"},
    "collections": {"review_interval_days"},
    "documents": {
        "review_by",
        "review_owner_id",
        "last_reviewed_at",
        "last_reviewed_by",
        "review_soon_notified_for",
        "review_due_notified_for",
    },
}
NEW_PERMISSIONS = {"comments.write", "comments.moderate", "documents.review", "templates.manage"}
CUSTOM = {
    "mig17-desk": ["users.manage", "sessions.use"],
    "mig17-lead": [
        "users.manage",
        "sessions.use",
        "sessions.collaborate",
        "documents.read_shared",
        "documents.write_own",
        "documents.edit_shared",
        "documents.share_own",
        "entities.edit",
        "evaluation.read",
        "api_keys.use",
    ],
    "mig17-plain": ["sessions.use"],
}


def _present(url: URL) -> dict[str, set[str]]:
    return {t: NEW_COLUMNS[t] & columns(url, t) for t in NEW_COLUMNS}


def _granted(url: URL) -> dict[str, set[str]]:
    return {
        name: NEW_PERMISSIONS & set(perms)
        for name, perms in run(url, "SELECT name, permissions FROM roles")
    }


def _clean(url: URL) -> None:
    run(url, "DELETE FROM documents WHERE title = 'mig17'")
    run(url, "DELETE FROM sessions WHERE title = 'mig17'")
    run(url, "DELETE FROM session_templates WHERE name = 'mig17'")
    run(url, "DELETE FROM users WHERE username = 'mig17'")
    run(url, "DELETE FROM roles WHERE name LIKE 'mig17-%'")
    run(url, "DELETE FROM instance_settings WHERE key = 'sharing_review_required'")


def test_0017_over_existing_rows_down_and_up_again(test_database: URL) -> None:
    url, cfg = test_database, alembic_config()
    command.downgrade(cfg, "0016")
    try:
        assert not NEW_TABLES & tables(url) and not any(_present(url).values())
        assert not any(_granted(url).values())
        for name, held in CUSTOM.items():
            run(url, "INSERT INTO roles (name, permissions) VALUES (:n, :p)", n=name, p=held)
        run(
            url,
            "INSERT INTO users (username, display_name, password_hash, role_id) "
            "SELECT 'mig17', 'U', 'x', id FROM roles WHERE name = 'editor'",
        )
        run(
            url,
            "INSERT INTO documents (collection_id, author_id, title, kind) SELECT c.id, u.id, "
            "'mig17', 'native' FROM users u, collections c WHERE u.username = 'mig17' LIMIT 1",
        )
        run(
            url,
            "INSERT INTO notification_preferences (user_id, kind, enabled) "
            "SELECT id, 'session.team_shared', true FROM users WHERE username = 'mig17'",
        )

        command.upgrade(cfg, "head")
        assert tables(url) >= NEW_TABLES and _present(url) == NEW_COLUMNS
        assert _granted(url) == {
            "reader": {"comments.write"},
            "editor": {"comments.write", "templates.manage"},
            "admin": NEW_PERMISSIONS,
            # Both manage users: one readers at most, the other editors too, as before.
            "mig17-desk": {"comments.write"},
            "mig17-lead": {"comments.write", "templates.manage"},
            "mig17-plain": set(),
        }
        assert run(url, "SELECT review_by FROM documents WHERE title = 'mig17'") == [(None,)]
        ask = (
            "INSERT INTO share_requests (document_id, version_number, title, doc_type, tags, "
            "tlp, collection_id, collection_name, requested_by) SELECT id, 1, title, doc_type, "
            "tags, tlp, collection_id, 'c', author_id FROM documents WHERE title = 'mig17'"
        )
        run(url, ask)
        for sql in (
            ask,  # a second pending request
            "UPDATE share_requests SET status = 'fun'",
            # Whether a comment is private is never left unsaid.
            "INSERT INTO document_comments (document_id, version_number, author_id, body) "
            "SELECT id, 1, author_id, 'x' FROM documents WHERE title = 'mig17'",
            "INSERT INTO session_templates (owner_id, name, visibility) "
            "SELECT id, 'mig17', 'fun' FROM users WHERE username = 'mig17'",
            "INSERT INTO session_templates (owner_id, name, provider_id) "
            "SELECT id, 'mig17', 'local' FROM users WHERE username = 'mig17'",
            "INSERT INTO notifications (user_id, kind) "
            "SELECT id, 'comment.fun' FROM users WHERE username = 'mig17'",
        ):
            with pytest.raises(IntegrityError):
                run(url, sql)
        for sql in (
            "INSERT INTO notifications (user_id, kind) "
            "SELECT id, 'comment.mention' FROM users WHERE username = 'mig17'",
            "INSERT INTO notification_preferences (user_id, kind, enabled) "
            "SELECT id, 'document.review_due', false FROM users WHERE username = 'mig17'",
            "INSERT INTO instance_settings (key, value) VALUES ('sharing_review_required', 'true')",
        ):
            run(url, sql)

        command.downgrade(cfg, "0016")
        assert not NEW_TABLES & tables(url) and not any(_present(url).values())
        assert not any(_granted(url).values())
        assert run(url, "SELECT 1 FROM notifications WHERE kind LIKE 'comment%'") == []
        kept = run(
            url,
            "SELECT p.kind FROM notification_preferences p JOIN users u ON u.id = p.user_id "
            "WHERE u.username = 'mig17'",
        )
        assert kept == [("session.team_shared",)]
        assert not run(url, "SELECT 1 FROM instance_settings WHERE key = 'sharing_review_required'")
        command.upgrade(cfg, "head")
        assert _granted(url)["mig17-lead"] == {"comments.write", "templates.manage"}
    finally:
        command.upgrade(cfg, "head")
        _clean(url)
