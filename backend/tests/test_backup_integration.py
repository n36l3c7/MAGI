"""A real backup and restore with ``pg_dump`` and ``pg_restore``.

The dump and restore tests are skipped when the client programs are not on PATH.
"""

import asyncio
import hashlib
import json
import shutil
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from alembic import command
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from magi import cli
from magi.backup import cli as backup_cli
from magi.backup import database, guard, service
from magi.backup.errors import BackupError
from magi.balthasar.provider_config import decrypt_api_key
from magi.casper import mail, security
from magi.casper.security import SecretDecryptionError
from magi.config import get_settings
from magi.integrations import nik
from tests import current_instance, old_instance
from tests.conftest import alembic_config
from tests.old_instance import Row, on_server, rows_of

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
    # The source got "backup.created" after the dump, the copy "backup.restored" for the whole
    # and for each of the six parts of what was under way.
    counts["audit_events"] += 6
    counts["session_tool_approvals"] = 0
    assert asyncio.run(_row_counts(second_database)) == counts
    kept = _hashes(source)
    assert kept.pop("cc/dd/loose")
    assert _hashes(target) == kept and "aa/bb/file" in kept
    # Other tests leave events dated in the future in the shared database, so "the last
    # one by time" is not reliable: each event must be there exactly where it belongs.
    restored = asyncio.run(_actions(second_database))
    source_actions = asyncio.run(_actions(test_database))
    assert restored.count("backup.restored") == source_actions.count("backup.restored") + 7
    assert source_actions.count("backup.created") == restored.count("backup.created") + 1
    assert database.current_head() == manifest.alembic_head

    with pytest.raises(BackupError, match="not empty"):
        service.restore(archive_path, passphrase=b"integration passphrase")

    # Somebody is connected: refused before anything changes, whatever the options.
    async def _with_a_client() -> None:
        engine = create_async_engine(second_database, poolclass=NullPool)
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
            with pytest.raises(BackupError, match="Other clients are connected"):
                await asyncio.to_thread(
                    service.restore, archive_path, passphrase=b"integration passphrase", force=True
                )
        await engine.dispose()

    actions = asyncio.run(_actions(second_database))
    asyncio.run(_with_a_client())
    guard.refuse_unfinished()
    assert asyncio.run(_actions(second_database)) == actions
    # The closing step fails, after the real load: MAGI may not start until it is done again.
    with monkeypatch.context() as patch:
        patch.setattr(database, "close_pending", None)
        with pytest.raises(BackupError, match="does not start"):
            service.restore(archive_path, passphrase=b"integration passphrase", force=True)
    with pytest.raises(guard.RestoreUnfinished):
        guard.refuse_unfinished()
    service.restore(archive_path, passphrase=b"integration passphrase", force=True)
    guard.refuse_unfinished()
    assert asyncio.run(_row_counts(second_database)) == counts


# --- every table -------------------------------------------------------------------------


def _by_content(rows: list[Row], *but: str) -> list[str]:
    return sorted(
        json.dumps({k: v for k, v in r.items() if k not in but}, sort_keys=True) for r in rows
    )


def _under_way(rows: dict[str, list[Row]]) -> tuple[int, int, int]:
    """Answers being written, mails to send, recovery links that work."""
    return (
        len([r for r in rows["messages"] if r["status"] == "streaming"]),
        len([r for r in rows["mail_outbox"] if not r["sent_at"] and not r["failed_at"]]),
        len([r for r in rows["password_recoveries"] if not r["used_at"]]),
    )


@needs_client_programs
def test_every_table_and_file_comes_back(
    test_database: URL,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A table or a kind of file added later and not covered here fails the first checks."""
    settings = get_settings()
    source, target = (
        test_database.set(database=f"{test_database.database}_{n}_{uuid.uuid4().hex[:8]}")
        for n in ("full", "copy")
    )
    ids: dict[str, uuid.UUID] = {}
    for url in (source, target):
        on_server(test_database, f'CREATE DATABASE "{url.database}"')
    try:
        monkeypatch.setattr(settings, "secret_key", SecretStr(old_instance.SECRET_KEY))
        monkeypatch.setattr(settings, "data_dir", tmp_path / "source")
        monkeypatch.setattr(settings, "database_url", source.render_as_string(False))
        command.upgrade(alembic_config(), old_instance.HEAD_OF_0_20)
        asyncio.run(old_instance.fill(source, ids))
        command.upgrade(alembic_config(), "head")
        asyncio.run(current_instance.fill(source, ids))
        for instance in (old_instance, current_instance):
            instance.write_files(tmp_path / "source")
        before = rows_of(source)
        assert [t for t, rows in before.items() if not rows] == []
        assert [t for t, rows in rows_of(source, unlogged=True).items() if not rows] == []

        service.create(tmp_path / "b.enc", passphrase=b"integration passphrase")
        monkeypatch.setattr(settings, "data_dir", tmp_path / "target")
        monkeypatch.setattr(settings, "database_url", target.render_as_string(False))
        done = service.restore(
            tmp_path / "b.enc", passphrase=b"integration passphrase", keep_pending=True
        )
        after = rows_of(target)
        # Restored again as it is by default, with the command.
        phrase = tmp_path / "pass"
        phrase.write_bytes(b"integration passphrase")
        command_line = ["restore", str(tmp_path / "b.enc"), "--passphrase-file", str(phrase)]
        assert cli.main([*command_line, "--force"]) == 0
        quiet = rows_of(target)
        # Limits, presence and drafts of the processes of then are nobody's now.
        assert not any(rows_of(target, unlogged=True).values())
    finally:
        for url in (source, target):
            on_server(test_database, f'DROP DATABASE IF EXISTS "{url.database}" WITH (FORCE)')

    assert not done.needs_upgrade
    # One of the answers is of 0.20.0, without what is needed to resume it.
    assert _under_way(before) == _under_way(after) == (2, 1, 1)
    assert _under_way(quiet) == (0, 0, 0)
    closed = (
        "2 answer(s) under way, 0 approved change(s) not made, 1 approval(s) for a session, "
        "1 e-mail(s) not sent, 1 recovery link(s)"
    )
    assert before["session_tool_approvals"] and not quiet["session_tool_approvals"]
    assert closed in capsys.readouterr().out
    # The confirmation the answer waited for, and what is needed to continue it, are as they were.
    for table in ("tool_calls", "message_steps", "user_restore_requests"):
        assert _by_content(quiet[table]) == _by_content(before[table]), table
    [run], [parked] = before["message_runs"], quiet["message_runs"]
    assert (parked["input"], parked["checkpoint"]) == (run["input"], run["checkpoint"])
    assert parked["parked_at"] and not run["parked_at"]

    assert before.keys() == after.keys()
    # What a restore changes: credentials are revoked, files never sent are forgotten and the
    # restore is in the activity log. Everything else is as it was.
    revoked = {"login_sessions", "api_keys"}
    for table in before.keys() - revoked - {"attachments", "audit_events"}:
        assert _by_content(after[table]) == _by_content(before[table]), table
    for table in revoked:
        assert _by_content(after[table], "revoked_at") == _by_content(before[table], "revoked_at")
        assert all(r["revoked_at"] for r in after[table])
    sent = [r for r in before["attachments"] if r["message_id"]]
    assert len(sent) == len(before["attachments"]) - 1
    assert _by_content(after["attachments"]) == _by_content(sent)
    added = set(_by_content(after["audit_events"])) - set(_by_content(before["audit_events"]))
    assert [json.loads(e)["action"] for e in added] == ["backup.restored"]

    contents = (
        old_instance.ORIGINAL,
        old_instance.ATTACHED,
        current_instance.KEPT,
        current_instance.SENT,
    )
    assert set(_hashes(tmp_path / "target").values()) == {
        old_instance.digest_of(c) for c in contents
    }

    # Secrets need the key they were made with.
    [integration], [smtp] = after["integrations"], after["mail_settings"]
    provider = next(r for r in after["providers"] if r["id"] == "openai")
    totp = next(r for r in after["users"] if r["username"] == "mia")
    body = next(r for r in after["mail_outbox"] if r["kind"] == "recovery")
    readers: dict[str, Callable[[], str]] = {
        old_instance.PROVIDER_KEY: lambda: decrypt_api_key("openai", provider["api_key_encrypted"]),
        old_instance.TOTP_SECRET: lambda: security.decrypt_totp_secret(
            totp["totp_secret_encrypted"]
        ),
        current_instance.NIK_KEY: lambda: nik.decrypt_key(
            uuid.UUID(integration["id"]), integration["api_key_encrypted"]
        ),
        current_instance.SMTP_PASSWORD: lambda: mail.decrypt_password(smtp["password_encrypted"]),
        current_instance.RECOVERY_BODY: lambda: mail.decrypt_body(body["body"]),
    }
    for secret, read in readers.items():
        assert read() == secret
    monkeypatch.setattr(settings, "secret_key", SecretStr("another-key-" + "x" * 32))
    for read in readers.values():
        with pytest.raises(SecretDecryptionError):
            read()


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
