"""Migrations 0025 and 0026: over rows that exist, down and up again, and from 0024. 0026 is
not undone while the material of a deleted user is kept."""

import uuid

import pytest
from alembic import command
from sqlalchemy.engine import URL

from tests.conftest import alembic_config
from tests.test_migration_0009 import columns, run, tables

pytestmark = pytest.mark.integration

USER, DOC, TOP, SUB = (uuid.UUID(int=2500 + i) for i in range(4))


def _arrange(url: URL) -> None:
    run(url, "INSERT INTO roles (name, permissions) VALUES ('mig25', '{}')")
    run(
        url,
        "INSERT INTO users (id, username, display_name, role_id) "
        "SELECT :u, 'mig25', 'U', id FROM roles WHERE name = 'mig25'",
        u=USER,
    )
    run(
        url,
        "INSERT INTO documents (id, collection_id, author_id, title, kind) "
        "SELECT :d, id, :u, 'mig25', 'native' FROM collections WHERE name = 'General'",
        d=DOC,
        u=USER,
    )


def _clean(url: URL) -> None:
    command.upgrade(alembic_config(), "head")
    run(url, "DELETE FROM documents WHERE id = :d", d=DOC)
    run(url, "UPDATE folders SET parent_id = NULL WHERE id = :s", s=SUB)
    run(url, "DELETE FROM folders WHERE id IN (:t, :s)", t=TOP, s=SUB)
    run(url, "DELETE FROM users WHERE id = :u", u=USER)
    run(url, "DELETE FROM roles WHERE name = 'mig25'")


def _folder(url: URL, fid: uuid.UUID, name: str, parent: uuid.UUID | None = None) -> None:
    run(
        url,
        "INSERT INTO folders (id, collection_id, parent_id, name) "
        "SELECT :f, id, CAST(:p AS uuid), :n FROM collections WHERE name = 'General'",
        f=fid,
        p=parent,
        n=name,
    )


def test_0025_from_0024_and_back(test_database: URL) -> None:
    url, cfg = test_database, alembic_config()
    try:
        run(url, "DELETE FROM user_deletions")  # an earlier test may have left some
        command.downgrade(cfg, "0024")
        assert "folders" not in tables(url) and "folder_id" not in columns(url, "documents")
        _arrange(url)
        command.upgrade(cfg, "head")
        # A document that was there is at the top of its collection.
        where = "SELECT folder_id FROM documents WHERE id = :d"
        assert run(url, where, d=DOC) == [(None,)]

        _folder(url, TOP, "Top")
        _folder(url, SUB, "top", TOP)
        # The rules the database keeps by itself.
        for name, parent in (("TOP", None), ("Top", TOP)):
            with pytest.raises(Exception, match="uq_folders_sibling_name"):
                _folder(url, uuid.uuid4(), name, parent)
        with pytest.raises(Exception, match="ck_folders_not_own_parent"):
            run(url, "UPDATE folders SET parent_id = id WHERE id = :t", t=TOP)
        with pytest.raises(Exception, match="ck_folders_name"):
            run(url, "UPDATE folders SET name = ' ' WHERE id = :t", t=TOP)
        run(url, "UPDATE documents SET folder_id = :s WHERE id = :d", s=SUB, d=DOC)
        with pytest.raises(Exception, match="fk_documents_folder"):
            run(url, "DELETE FROM folders WHERE id = :s", s=SUB)

        command.downgrade(cfg, "0024")
        assert run(url, "SELECT title FROM documents WHERE id = :d", d=DOC) == [("mig25",)]
        command.upgrade(cfg, "head")
        assert run(url, where, d=DOC) == [(None,)]
    finally:
        _clean(url)


def test_0026_is_not_undone_while_something_is_kept(test_database: URL) -> None:
    url, cfg = test_database, alembic_config()
    try:
        run(url, "DELETE FROM user_deletions")
        _arrange(url)
        run(
            url,
            "INSERT INTO user_deletions (user_id, username, display_name, deleted_at, purge_at) "
            "VALUES (:u, 'ann', 'Ann', now(), now())",
            u=USER,
        )
        with pytest.raises(RuntimeError, match="Refusing to downgrade below 0026"):
            command.downgrade(cfg, "0025")
        assert run(url, "SELECT username FROM user_deletions") == [("ann",)]
        run(url, "DELETE FROM user_deletions")
        command.downgrade(cfg, "0025")
        assert "user_deletions" not in tables(url)
        assert "acknowledged_author_ids" not in columns(url, "messages")
        assert "folders" in tables(url)
        command.upgrade(cfg, "head")
        assert "user_deletions" in tables(url)
    finally:
        _clean(url)


def test_from_zero(test_database: URL) -> None:
    url, cfg = test_database, alembic_config()
    run(url, "DELETE FROM user_deletions")
    # Its refusal (sessions that outlived their owner) has its own test.
    run(url, "UPDATE sessions SET acknowledged_author_ids = NULL")
    command.downgrade(cfg, "0001")
    assert tables(url) == {"alembic_version"}
    command.upgrade(cfg, "head")
    assert {"folders", "user_deletions"} <= tables(url)
