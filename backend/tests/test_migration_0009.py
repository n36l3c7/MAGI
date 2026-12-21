"""Migration 0009: team access, members, floor, message authors and the new permission;
upgrade over existing rows, downgrade with members and team access, and up again."""

import asyncio
from typing import Any

import pytest
from alembic import command
from sqlalchemy import inspect, text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from tests.conftest import alembic_config

pytestmark = pytest.mark.integration


async def _run(url: URL, work: Any) -> Any:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as conn:
            return await work(conn)
    finally:
        await engine.dispose()


def run(url: URL, sql: str, **params: Any) -> list[Any]:
    async def work(conn: Any) -> list[Any]:
        result = await conn.execute(text(sql), params)
        return list(result.all()) if result.returns_rows else []

    rows: list[Any] = asyncio.run(_run(url, work))
    return rows


def columns(url: URL, table: str) -> set[str]:
    async def work(conn: Any) -> set[str]:
        return set(
            await conn.run_sync(lambda c: {col["name"] for col in inspect(c).get_columns(table)})
        )

    found: set[str] = asyncio.run(_run(url, work))
    return found


def tables(url: URL) -> set[str]:
    async def work(conn: Any) -> set[str]:
        return set(await conn.run_sync(lambda c: inspect(c).get_table_names()))

    found: set[str] = asyncio.run(_run(url, work))
    return found


def collaborate(url: URL) -> dict[str, bool]:
    rows = run(url, "SELECT name, 'sessions.collaborate' = ANY(permissions) FROM roles")
    return {name: bool(flag) for name, flag in rows}


def _clean(url: URL) -> None:
    run(
        url,
        "DELETE FROM messages WHERE session_id IN (SELECT id FROM sessions WHERE model = 'mig9')",
    )
    run(url, "DELETE FROM sessions WHERE model = 'mig9'")
    run(url, "DELETE FROM roles WHERE name = 'mig9-custom'")
    run(url, "DELETE FROM users WHERE username LIKE 'mig9-%'")


def test_0009_upgrade_over_rows_downgrade_and_up_again(test_database: URL) -> None:
    cfg = alembic_config()
    command.downgrade(cfg, "0008")
    try:
        assert "session_members" not in tables(test_database)
        assert "team_access" not in columns(test_database, "sessions")
        # Rows written by the previous version.
        run(
            test_database,
            "INSERT INTO roles (name, permissions) VALUES ('mig9-custom', '{sessions.use}')",
        )
        run(
            test_database,
            "INSERT INTO users (username, display_name, password_hash, role_id) "
            "SELECT 'mig9-' || n, 'M ' || n, 'x', id FROM roles, "
            "(VALUES ('owner'), ('member')) AS v(n) WHERE name = 'reader'",
        )
        for title, vis in (("shared", "shared"), ("private", "private")):
            run(
                test_database,
                "INSERT INTO sessions (owner_id, title, provider, model, visibility) "
                "SELECT id, :t, 'local', 'mig9', :v FROM users WHERE username = 'mig9-owner'",
                t=title,
                v=vis,
            )
        run(
            test_database,
            "INSERT INTO messages (session_id, seq, role, content, status, created_at, "
            "updated_at) SELECT s.id, v.seq, v.role, 'x', 'complete', now(), now() "
            "FROM sessions s, (VALUES (1, 'user'), (2, 'assistant')) AS v(seq, role) "
            "WHERE s.model = 'mig9'",
        )

        command.upgrade(cfg, "head")
        assert {"team_access", "floor_user_id", "floor_expires_at"} <= columns(
            test_database, "sessions"
        )
        assert "author_id" in columns(test_database, "messages")
        assert "session_members" in tables(test_database)
        access = dict(
            run(test_database, "SELECT title, team_access FROM sessions WHERE model = 'mig9'")
        )
        assert access == {"shared": "read", "private": "none"}
        authors = run(
            test_database,
            "SELECT m.role, m.author_id = s.owner_id, m.author_id IS NULL FROM messages m "
            "JOIN sessions s ON s.id = m.session_id WHERE s.model = 'mig9'",
        )
        assert sorted((r[0], r[1], r[2]) for r in authors) == [
            ("assistant", None, True),
            ("assistant", None, True),
            ("user", True, False),
            ("user", True, False),
        ]
        flags = collaborate(test_database)
        assert flags["reader"] and flags["editor"] and flags["admin"]
        assert not flags["mig9-custom"]  # custom roles are the administrator's to change

        # New state: members only on the private one, team write on the shared one.
        run(
            test_database,
            "INSERT INTO session_members (session_id, user_id, level) "
            "SELECT s.id, u.id, 'write' FROM sessions s, users u "
            "WHERE s.title = 'private' AND s.model = 'mig9' AND u.username = 'mig9-member'",
        )
        run(
            test_database,
            "UPDATE sessions SET visibility = 'shared' WHERE model = 'mig9' AND title = 'private'",
        )
        run(
            test_database,
            "UPDATE sessions SET team_access = 'write' WHERE model = 'mig9' AND title = 'shared'",
        )
        command.downgrade(cfg, "0008")
        assert "session_members" not in tables(test_database)
        assert "author_id" not in columns(test_database, "messages")
        visibility = dict(
            run(test_database, "SELECT title, visibility FROM sessions WHERE model = 'mig9'")
        )
        # Members only: private again; team access: shared.
        assert visibility == {"shared": "shared", "private": "private"}
        assert not any(collaborate(test_database).values())
    finally:
        command.upgrade(cfg, "head")
        command.upgrade(cfg, "head")  # idempotent
        assert collaborate(test_database)["reader"]
        _clean(test_database)


def test_0009_does_not_add_the_permission_twice(test_database: URL) -> None:
    cfg = alembic_config()
    command.downgrade(cfg, "0008")
    try:
        run(
            test_database,
            "UPDATE roles SET permissions = array_append(permissions, 'sessions.collaborate') "
            "WHERE name = 'editor'",
        )
    finally:
        command.upgrade(cfg, "head")
    (count,) = run(
        test_database,
        "SELECT cardinality(array_positions(permissions, 'sessions.collaborate')) "
        "FROM roles WHERE name = 'editor'",
    )
    assert count[0] == 1


def test_0009_backfills_provenance_conservatively(test_database: URL) -> None:
    """Each existing answer inherits the documents of every earlier answer of its session
    (which ones were sent as history was not recorded): fail closed. Other sessions and
    earlier positions are not affected."""
    cfg = alembic_config()
    command.downgrade(cfg, "0008")
    try:
        run(
            test_database,
            "INSERT INTO users (username, display_name, password_hash, role_id) "
            "SELECT 'mig9-prov', 'P', 'x', id FROM roles WHERE name = 'reader'",
        )
        (user,) = run(test_database, "SELECT id FROM users WHERE username = 'mig9-prov'")
        (collection,) = run(test_database, "SELECT id FROM collections WHERE name = 'General'")
        docs = {}
        for name in ("d1", "d2"):
            (doc,) = run(
                test_database,
                "INSERT INTO documents (collection_id, author_id, title, kind) "
                "VALUES (:c, :u, :t, 'native') RETURNING id",
                c=collection[0],
                u=user[0],
                t="mig9-" + name,
            )
            (version,) = run(
                test_database,
                "INSERT INTO document_versions (document_id, number, content, content_hash) "
                "VALUES (:d, 1, 'x', 'h') RETURNING id",
                d=doc[0],
            )
            docs[name] = (doc[0], version[0])
        sessions = {}
        for title in ("chain", "other"):
            (row,) = run(
                test_database,
                "INSERT INTO sessions (owner_id, title, provider, model, visibility) "
                "VALUES (:u, :t, 'local', 'mig9', 'private') RETURNING id",
                u=user[0],
                t=title,
            )
            sessions[title] = row[0]
        # chain: A1 (d1), A2 (no items), A3 (d2); other: B1 (no items).
        answers = {}
        layout = [("chain", 2, "a1"), ("chain", 4, "a2"), ("chain", 6, "a3"), ("other", 2, "b1")]
        for title, seq, name in layout:
            run(
                test_database,
                "INSERT INTO messages (session_id, seq, role, content, status, created_at, "
                "updated_at) VALUES (:s, :q, 'user', 'q', 'complete', now(), now())",
                s=sessions[title],
                q=seq - 1,
            )
            (row,) = run(
                test_database,
                "INSERT INTO messages (session_id, seq, role, content, status, created_at, "
                "updated_at) VALUES (:s, :q, 'assistant', 'a', 'complete', now(), now()) "
                "RETURNING id",
                s=sessions[title],
                q=seq,
            )
            answers[name] = row[0]
            run(
                test_database,
                "INSERT INTO message_contexts (message_id, provider, model, prompt_version, "
                "budget_tokens) VALUES (:m, 'local', 'mig9', 'v', 1)",
                m=row[0],
            )
        for name, doc in (("a1", "d1"), ("a3", "d2")):
            run(
                test_database,
                "INSERT INTO message_context_items (message_id, ordinal, label, origin, "
                "document_id, version_id, title, content, token_count) "
                "VALUES (:m, 0, 'S1', 'retrieved', :d, :v, 't', 'c', 1)",
                m=answers[name],
                d=docs[doc][0],
                v=docs[doc][1],
            )

        command.upgrade(cfg, "head")
        rows = run(
            test_database,
            "SELECT message_id, document_id FROM message_provenance WHERE message_id = ANY(:ids)",
            ids=list(answers.values()),
        )
        found: dict[Any, set[Any]] = {}
        for message_id, document_id in rows:
            found.setdefault(message_id, set()).add(document_id)
        d1, d2 = docs["d1"][0], docs["d2"][0]
        assert found.get(answers["a1"]) == {d1}
        assert found.get(answers["a2"]) == {d1}
        assert found.get(answers["a3"]) == {d1, d2}
        assert answers["b1"] not in found

        command.downgrade(cfg, "0008")
        assert "message_provenance" not in tables(test_database)
    finally:
        command.upgrade(cfg, "head")
        run(
            test_database,
            "DELETE FROM messages WHERE session_id IN "
            "(SELECT id FROM sessions WHERE model = 'mig9')",
        )
        run(test_database, "DELETE FROM sessions WHERE model = 'mig9'")
        run(
            test_database,
            "UPDATE documents SET current_version_id = NULL WHERE title LIKE 'mig9-%'",
        )
        run(test_database, "DELETE FROM documents WHERE title LIKE 'mig9-%'")
        run(test_database, "DELETE FROM users WHERE username LIKE 'mig9-%'")
