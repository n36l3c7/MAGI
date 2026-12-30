"""A real backup and restore with ``pg_dump`` and ``pg_restore``.

The dump and restore tests are skipped when the client programs are not on PATH.
"""

import asyncio
import hashlib
import shutil
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from magi.backup import cli as backup_cli
from magi.backup import database, service
from magi.backup.errors import BackupError
from magi.config import get_settings

pytestmark = pytest.mark.integration

needs_client_programs = pytest.mark.skipif(
    not (shutil.which("pg_dump") and shutil.which("pg_restore")),
    reason="pg_dump and pg_restore are not on PATH",
)


async def _execute(url: URL, *statements: str) -> None:
    engine = create_async_engine(url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            for statement in statements:
                await conn.execute(text(statement))
    finally:
        await engine.dispose()


async def _row_counts(url: URL) -> dict[str, int]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            tables = await conn.execute(
                text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
            )
            return {
                name: (
                    await conn.execute(text(f'SELECT count(*) FROM "{name}"'))  # noqa: S608
                ).scalar_one()
                for name in tables.scalars().all()
            }
    finally:
        await engine.dispose()


async def _unsent(url: URL) -> int:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            rows = await conn.execute(
                text("SELECT count(*) FROM attachments WHERE message_id IS NULL")
            )
            return int(rows.scalar_one())
    finally:
        await engine.dispose()


async def _actions(url: URL) -> list[str]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            rows = await conn.execute(text("SELECT action FROM audit_events ORDER BY at"))
            return list(rows.scalars().all())
    finally:
        await engine.dispose()


def _hashes(root: Path) -> dict[str, str]:
    base = root / "originals"
    return {
        p.relative_to(base).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in base.rglob("*")
        if p.is_file()
    }


@pytest.fixture
def second_database(test_database: URL) -> Iterator[URL]:
    name = f"{test_database.database}_restore_{uuid.uuid4().hex[:8]}"
    admin = test_database.set(database="postgres")
    asyncio.run(_execute(admin, f'CREATE DATABASE "{name}"'))
    yield test_database.set(database=name)
    asyncio.run(_execute(admin, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


@needs_client_programs
def test_backup_and_restore(
    test_database: URL,
    second_database: URL,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = get_settings()
    source = tmp_path / "source"
    original = source / "originals" / "aa" / "bb" / "file"
    original.parent.mkdir(parents=True)
    original.write_bytes(b"original bytes" * 1000)
    # A file no document uses is waiting to be removed: it must stay out of the archive.
    loose = source / "originals" / "cc" / "dd" / "loose"
    loose.parent.mkdir(parents=True)
    loose.write_bytes(b"nobody uses this")
    tag = uuid.uuid4().hex[:8]
    asyncio.run(
        _execute(
            test_database,
            f"INSERT INTO users (username, display_name, role_id) "  # noqa: S608
            f"SELECT 'backup-{tag}', 'Backup', id FROM roles WHERE name = 'reader'",
            f"INSERT INTO collections (name) VALUES ('backup-{tag}')",  # noqa: S608
            f"INSERT INTO documents (collection_id, author_id, title, kind, original_path) "  # noqa: S608
            f"SELECT c.id, u.id, 'backup-{tag}', 'imported', 'originals/aa/bb/file' "
            f"FROM collections c, users u "
            f"WHERE c.name = 'backup-{tag}' AND u.username = 'backup-{tag}'",
            f"INSERT INTO sessions (owner_id, title, provider, model) "  # noqa: S608
            f"SELECT id, 'backup-{tag}', 'local', 'm' FROM users WHERE username = 'backup-{tag}'",
            # Never sent with a question: its row is in the dump, and must not come back.
            f"INSERT INTO attachments (session_id, author_id, filename, media_type, kind, size, "  # noqa: S608
            f"sha256, stored_path, extracted_text) SELECT s.id, s.owner_id, 'unsent-{tag}', "
            f"'text/plain', 'file', 1, repeat('c', 64), 'originals/cc/dd/loose', 'UNSENT' "
            f"FROM sessions s WHERE s.title = 'backup-{tag}'",
        )
    )
    monkeypatch.setattr(settings, "data_dir", source)
    monkeypatch.setattr(settings, "database_url", test_database.render_as_string(False))
    archive_path = tmp_path / "b.enc"
    manifest = service.create(archive_path, passphrase=b"integration passphrase")
    counts = asyncio.run(_row_counts(test_database))
    unsent = asyncio.run(_unsent(test_database))
    assert unsent >= 1
    counts["attachments"] -= unsent

    target = tmp_path / "target"
    monkeypatch.setattr(settings, "data_dir", target)
    monkeypatch.setattr(settings, "database_url", second_database.render_as_string(False))
    assert database.is_empty()
    done = service.restore(archive_path, passphrase=b"integration passphrase")
    assert not done.needs_upgrade
    assert asyncio.run(_unsent(second_database)) == 0
    # Same totals: the source got "backup.created" after the dump, the copy "backup.restored".
    assert asyncio.run(_row_counts(second_database)) == counts
    kept = _hashes(source)
    assert kept.pop("cc/dd/loose")
    assert _hashes(target) == kept and "aa/bb/file" in kept
    # Other tests leave events dated in the future in the shared database, so "the last
    # one by time" is not reliable: each event must be there exactly where it belongs.
    restored = asyncio.run(_actions(second_database))
    source_actions = asyncio.run(_actions(test_database))
    assert restored.count("backup.restored") == source_actions.count("backup.restored") + 1
    assert source_actions.count("backup.created") == restored.count("backup.created") + 1
    assert database.current_head() == manifest.alembic_head

    with pytest.raises(BackupError, match="not empty"):
        service.restore(archive_path, passphrase=b"integration passphrase")
    service.restore(archive_path, passphrase=b"integration passphrase", force=True)
    assert asyncio.run(_row_counts(second_database)) == counts


@needs_client_programs
def test_newer_head_is_refused(
    test_database: URL,
    second_database: URL,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
    monkeypatch.setattr(settings, "database_url", test_database.render_as_string(False))
    with monkeypatch.context() as patch:
        patch.setattr(database, "current_head", lambda: "9999")
        service.create(tmp_path / "b.tar", passphrase=None)
    monkeypatch.setattr(settings, "database_url", second_database.render_as_string(False))
    with pytest.raises(BackupError, match="unknown to this version"):
        service.restore(tmp_path / "b.tar", passphrase=None)
    assert database.is_empty()


async def test_revoke_and_record_on_the_real_schema(db_session: AsyncSession) -> None:
    await db_session.execute(
        text(
            "INSERT INTO users (username, display_name, role_id, password_hash) "
            "SELECT 'restored', 'restored', id, 'x' FROM roles LIMIT 1"
        )
    )
    await db_session.execute(
        text(
            "INSERT INTO login_sessions (user_id, token_hash, state, created_at, last_seen_at, "
            "expires_at) SELECT id, 'h', 'full', now(), now(), now() FROM users"
        )
    )
    await db_session.commit()
    async with db_session.bind.connect() as conn:  # type: ignore[union-attr]
        assert (await database.revoke_credentials(conn))["login_sessions"] == 1
        await database.insert_event(conn, "backup.restored", {"archive_created_at": "x"})
        await conn.commit()


def test_a_database_without_users_is_warned_about(
    test_database: URL,
    clean_db: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(get_settings(), "database_url", test_database.render_as_string(False))
    backup_cli.warn_without_users()
    assert "has no users" in capsys.readouterr().err
    asyncio.run(
        _execute(
            test_database,
            "INSERT INTO users (username, display_name, role_id) "
            "SELECT 'present', 'Present', id FROM roles LIMIT 1",
        )
    )
    backup_cli.warn_without_users()
    assert capsys.readouterr().err == ""
