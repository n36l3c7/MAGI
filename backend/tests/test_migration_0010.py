"""Migration 0010: new entity types, text source (backfilled), import format, OCR column;
upgrade over existing rows, downgrade, and up again."""

import pytest
from alembic import command
from sqlalchemy.engine import URL
from sqlalchemy.exc import IntegrityError

from tests.conftest import alembic_config
from tests.test_migration_0009 import columns, run

pytestmark = pytest.mark.integration


def _indexes(url: URL, table: str) -> set[str]:
    rows = run(url, "SELECT indexname FROM pg_indexes WHERE tablename = :t", t=table)
    return {r[0] for r in rows}


def _clean(url: URL) -> None:
    run(url, "DELETE FROM entities WHERE value LIKE '%mig10%'")
    run(url, "UPDATE documents SET current_version_id = NULL WHERE title LIKE 'mig10-%'")
    run(url, "DELETE FROM documents WHERE title LIKE 'mig10-%'")
    run(url, "DELETE FROM users WHERE username LIKE 'mig10-%'")


def test_0010_upgrade_over_rows_downgrade_and_up_again(test_database: URL) -> None:
    cfg = alembic_config()
    command.downgrade(cfg, "0009")
    try:
        assert "text_source" not in columns(test_database, "documents")
        assert "ocr" not in columns(test_database, "document_versions")
        run(
            test_database,
            "INSERT INTO users (username, display_name, password_hash, role_id) "
            "SELECT 'mig10-u', 'U', 'x', id FROM roles WHERE name = 'editor'",
        )
        for kind in ("native", "imported"):
            run(
                test_database,
                "INSERT INTO documents (collection_id, author_id, title, kind) "
                "SELECT c.id, u.id, :t, :k FROM collections c, users u "
                "WHERE c.name = 'General' AND u.username = 'mig10-u'",
                t=f"mig10-{kind}",
                k=kind,
            )
        # The old check refuses the new types.
        with pytest.raises(IntegrityError):
            run(test_database, "INSERT INTO entities (type, value) VALUES ('url', 'http://mig10')")

        command.upgrade(cfg, "head")
        assert {"text_source", "import_format"} <= columns(test_database, "documents")
        assert "ocr" in columns(test_database, "document_versions")
        assert "ix_documents_current_version_id" in _indexes(test_database, "documents")
        assert "ix_entities_value_trgm" in _indexes(test_database, "entities")
        sources = dict(
            run(
                test_database, "SELECT title, text_source FROM documents WHERE title LIKE 'mig10-%'"
            )
        )
        assert sources == {"mig10-native": "native", "mig10-imported": "extracted"}
        for kind, value in (("url", "http://mig10.example.com/a"), ("email", "a@mig10.example")):
            run(
                test_database, "INSERT INTO entities (type, value) VALUES (:k, :v)", k=kind, v=value
            )
        run(test_database, "INSERT INTO entities (type, value) VALUES ('filename', 'mig10.exe')")
        run(test_database, "INSERT INTO entities (type, value) VALUES ('ip', '10.0.0.10')")
        with pytest.raises(IntegrityError):
            run(test_database, "INSERT INTO entities (type, value) VALUES ('phone', 'mig10')")
        with pytest.raises(IntegrityError):
            run(
                test_database,
                "UPDATE documents SET text_source = 'scanned' WHERE title = 'mig10-native'",
            )
        with pytest.raises(IntegrityError):
            run(
                test_database,
                "UPDATE documents SET import_format = 'csv' WHERE title = 'mig10-native'",
            )
        run(
            test_database,
            "UPDATE documents SET import_format = 'stix', text_source = 'structured' "
            "WHERE title = 'mig10-imported'",
        )

        command.downgrade(cfg, "0009")
        assert "text_source" not in columns(test_database, "documents")
        assert "import_format" not in columns(test_database, "documents")
        assert "ocr" not in columns(test_database, "document_versions")
        left = run(test_database, "SELECT type FROM entities WHERE value LIKE '%mig10%'")
        assert left == []  # the new types are gone; nothing else was touched
        assert run(test_database, "SELECT 1 FROM entities WHERE value = '10.0.0.10'") == [(1,)]
    finally:
        command.upgrade(cfg, "head")
        command.upgrade(cfg, "head")  # idempotent
        run(test_database, "DELETE FROM entities WHERE value = '10.0.0.10'")
        _clean(test_database)


def _doc_with_override(url: URL, kind: str, value: str, origin: str) -> None:
    run(
        url,
        "INSERT INTO users (username, display_name, password_hash, role_id) "
        "SELECT 'mig10-g', 'G', 'x', id FROM roles WHERE name = 'editor' "
        "ON CONFLICT DO NOTHING",
    )
    run(
        url,
        "INSERT INTO documents (collection_id, author_id, title, kind) "
        "SELECT c.id, u.id, 'mig10-guard', 'native' FROM collections c, users u "
        "WHERE c.name = 'General' AND u.username = 'mig10-g' "
        "AND NOT EXISTS (SELECT 1 FROM documents WHERE title = 'mig10-guard')",
    )
    run(url, "INSERT INTO entities (type, value) VALUES (:k, :v)", k=kind, v=value)
    run(
        url,
        "INSERT INTO document_entity_overrides (document_id, entity_id, action, origin) "
        "SELECT d.id, e.id, 'add', :o FROM documents d, entities e "
        "WHERE d.title = 'mig10-guard' AND e.value = :v",
        o=origin,
        v=value,
    )


def test_0010_existing_overrides_are_manual(test_database: URL) -> None:
    cfg = alembic_config()
    command.downgrade(cfg, "0009")
    try:
        _doc_with_override_old(test_database)
        command.upgrade(cfg, "head")
        rows = run(
            test_database,
            "SELECT o.origin, o.imported FROM document_entity_overrides o "
            "JOIN entities e ON e.id = o.entity_id WHERE e.value = '10.9.9.10'",
        )
        assert rows == [("manual", False)]
        with pytest.raises(IntegrityError):
            run(test_database, "UPDATE document_entity_overrides SET origin = 'robot'")
    finally:
        command.upgrade(cfg, "head")
        run(test_database, "DELETE FROM entities WHERE value = '10.9.9.10'")
        _clean(test_database)


def _doc_with_override_old(url: URL) -> None:
    """A correction written before 0010 (no origin column)."""
    run(
        url,
        "INSERT INTO users (username, display_name, password_hash, role_id) "
        "SELECT 'mig10-g', 'G', 'x', id FROM roles WHERE name = 'editor'",
    )
    run(
        url,
        "INSERT INTO documents (collection_id, author_id, title, kind) "
        "SELECT c.id, u.id, 'mig10-guard', 'native' FROM collections c, users u "
        "WHERE c.name = 'General' AND u.username = 'mig10-g'",
    )
    run(url, "INSERT INTO entities (type, value) VALUES ('ip', '10.9.9.10')")
    run(
        url,
        "INSERT INTO document_entity_overrides (document_id, entity_id, action) "
        "SELECT d.id, e.id, 'add' FROM documents d, entities e "
        "WHERE d.title = 'mig10-guard' AND e.value = '10.9.9.10'",
    )


@pytest.mark.parametrize(
    ("kind", "value", "origin"),
    [
        ("url", "http://mig10-guard.example.com/x", "manual"),
        ("ip", "10.9.9.11", "import"),  # an old type, but from an import
    ],
)
def test_0010_downgrade_refuses_to_lose_corrections(
    test_database: URL, monkeypatch: pytest.MonkeyPatch, kind: str, value: str, origin: str
) -> None:
    cfg = alembic_config()
    monkeypatch.delenv("MAGI_ALLOW_LOSSY_DOWNGRADE", raising=False)
    try:
        _doc_with_override(test_database, kind, value, origin)
        with pytest.raises(RuntimeError, match="MAGI_ALLOW_LOSSY_DOWNGRADE=1"):
            command.downgrade(cfg, "0009")
        # Nothing changed.
        assert "origin" in columns(test_database, "document_entity_overrides")
        assert run(test_database, "SELECT 1 FROM entities WHERE value = :v", v=value) == [(1,)]

        monkeypatch.setenv("MAGI_ALLOW_LOSSY_DOWNGRADE", "1")
        command.downgrade(cfg, "0009")
        assert "origin" not in columns(test_database, "document_entity_overrides")
        left = run(test_database, "SELECT type FROM entities WHERE value = :v", v=value)
        assert left == ([] if kind == "url" else [("ip",)])
    finally:
        command.upgrade(cfg, "head")
        run(test_database, "DELETE FROM entities WHERE value = :v", v=value)
        _clean(test_database)
