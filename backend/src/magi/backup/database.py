"""PostgreSQL side of backup and restore: the client programs and a few queries.

Connection parameters reach ``pg_dump`` and ``pg_restore`` only through their
environment, never through the command line.
"""

import asyncio
import json
import os
import re
import shutil
import subprocess
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession
from sqlalchemy.pool import NullPool

import magi
from magi.backup.errors import BackupError
from magi.casper import mail_outbox, recovery, run_recovery, user_deletion
from magi.config import get_settings
from magi.db import APPLICATION_NAME, make_engine
from magi.melchior.storage import REMOVALS_LOCK

# Variables of this process that the client programs have no business receiving.
_WITHHELD = (
    "MAGI_SECRET_KEY",
    "MAGI_SECRET_KEY_PREVIOUS",
    "DATABASE_URL",
    "MAGI_ADMIN_PASSWORD",
)

# Why something was closed by a restore, in the audit log and in the mail queue.
RESTORED = "restored_from_backup"
# How long connections being closed may still show before they count as somebody's.
CLOSING_SECONDS = 3.0


def find_program(name: str, given: str | None) -> str:
    found = shutil.which(given or name)
    if found is None:
        raise BackupError(
            f"{given or name} not found: install the PostgreSQL client tools "
            f"or give --{name.replace('_', '-')} PATH"
        )
    return found


def connection_environment() -> dict[str, str]:
    """The environment of a client program connecting to the configured database."""
    url = make_url(get_settings().async_database_url)
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("PG") and k not in _WITHHELD and not k.endswith("_API_KEY")
    }
    query = {k: v if isinstance(v, str) else v[0] for k, v in url.query.items()}
    values = {
        "PGHOST": query.get("host") or url.host,
        "PGPORT": query.get("port") or (str(url.port) if url.port else None),
        "PGUSER": url.username,
        "PGPASSWORD": None if url.password is None else str(url.password),
        "PGDATABASE": url.database,
        "PGSSLMODE": query.get("sslmode") or query.get("ssl"),
    }
    env.update({k: v for k, v in values.items() if v})
    return env


_ERROR_LINES = 8
_ERROR_CHARS = 800


def clean_errors(detail: str) -> str:
    """The client programs' messages without the parts that quote row contents."""
    kept: list[str] = []
    for line in detail.splitlines():
        if failed := re.search(r'COPY failed(?: for table "[^"]*")?', line):
            kept.append(line[: failed.end()])
            break
        if re.search(r"\bCOPY \S+, line \d+|Command was:", line):
            break
        if re.search(r"\b(?:DETAIL|CONTEXT):", line) or not line.strip():
            continue
        kept.append(line.strip())
    return "\n".join(kept[:_ERROR_LINES])[:_ERROR_CHARS]


def _run(command: list[str]) -> None:
    env = connection_environment()
    try:
        done = subprocess.run(command, env=env, capture_output=True, check=False)  # noqa: S603
    except OSError as exc:
        raise BackupError(f"Cannot run {command[0]}: {exc.strerror}") from exc
    if done.returncode != 0:
        detail = done.stderr.decode("utf-8", errors="replace")
        if password := env.get("PGPASSWORD"):
            detail = detail.replace(password, "***")
        raise BackupError(
            f"{Path(command[0]).name} failed (exit {done.returncode}):\n{clean_errors(detail)}"
        )


def dump(pg_dump: str, target: Path) -> None:
    # Unlogged tables hold only what running processes tell each other: no data to keep.
    _run(
        [
            pg_dump,
            "--format=custom",
            "--no-password",
            "--no-unlogged-table-data",
            f"--file={target}",
        ]
    )


def restore(pg_restore: str, source: Path, *, clean: bool) -> None:
    """Restore a dump in one transaction: on failure the database is as it was."""
    command = [
        pg_restore,
        # A connection string without a database name, so that PGDATABASE applies.
        "--dbname=application_name=magi-restore",
        "--no-password",
        "--single-transaction",
        "--exit-on-error",
        "--no-owner",
        "--no-privileges",
    ]
    if clean:
        command += ["--clean", "--if-exists"]
    _run([*command, str(source)])


def _query[T](work: Callable[[AsyncConnection], Awaitable[T]], *, write: bool = False) -> T:
    async def _go() -> T:
        engine = make_engine(poolclass=NullPool)
        try:
            async with engine.begin() if write else engine.connect() as conn:
                return await work(conn)
        finally:
            await engine.dispose()

    try:
        return asyncio.run(_go())
    except BackupError:
        raise
    except Exception as exc:
        # The driver's message may describe the connection: only its kind is shown.
        raise BackupError(f"Cannot query the database ({type(exc).__name__})") from None


async def _connect(engine: AsyncEngine) -> AsyncConnection:
    return await engine.connect()


@contextmanager
def originals_kept() -> Iterator[None]:
    """No original file is removed meanwhile, by any process: deletions committed now have
    theirs removed later (``magi.melchior.storage``). Waits for a removal under way, and for
    another backup."""
    failed = BackupError("The connection to the database was lost: run the backup again")
    with asyncio.Runner() as runner:
        engine = make_engine(poolclass=NullPool, isolation_level="AUTOCOMMIT")
        conn: AsyncConnection | None = None
        try:
            try:
                conn = runner.run(_connect(engine))
                runner.run(conn.execute(text(f"SELECT pg_advisory_lock({REMOVALS_LOCK})")))
            except Exception as exc:
                raise BackupError(f"Cannot query the database ({type(exc).__name__})") from None
            yield
            # Held to the end: had the connection been lost, a file could have gone.
            try:
                release = text(f"SELECT pg_advisory_unlock({REMOVALS_LOCK})")
                held = bool(runner.run(conn.execute(release)).scalar_one())
            except Exception:
                raise failed from None
            if not held:
                raise failed
        finally:
            with suppress(Exception):
                if conn is not None:
                    runner.run(conn.close())
            runner.run(engine.dispose())


def current_head() -> str | None:
    """The alembic revision of the database, None when it has never been migrated."""

    async def _work(conn: AsyncConnection) -> str | None:
        if (await conn.execute(text("SELECT to_regclass('alembic_version')"))).scalar() is None:
            return None
        rows = (await conn.execute(text("SELECT version_num FROM alembic_version"))).all()
        if len(rows) > 1:
            raise BackupError("The database has several alembic heads")
        return str(rows[0][0]) if rows else None

    return _query(_work)


def original_paths() -> set[str]:
    """The stored files that a document or an attachment sent with a question uses. A file
    only uploaded so far is left out: it is temporary, and may never be sent."""

    async def _work(conn: AsyncConnection) -> set[str]:
        if "original_path" not in await _columns(conn, "documents"):
            return set()
        # access: internal — which files belong to a backup, itself a copy of every document
        rows = await conn.execute(
            text("SELECT DISTINCT original_path FROM documents WHERE original_path IS NOT NULL")
        )
        paths = set(rows.scalars().all())
        if "stored_path" in await _columns(conn, "attachments"):
            attached = await conn.execute(
                text(
                    "SELECT DISTINCT stored_path FROM attachments "
                    "WHERE message_id IS NOT NULL AND stored_path IS NOT NULL"
                )
            )
            paths |= set(attached.scalars().all())
        return paths

    return _query(_work)


def is_empty() -> bool:
    """No table, view or sequence outside the system schemas and extensions."""

    async def _work(conn: AsyncConnection) -> bool:
        count = await conn.execute(
            text(
                "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') "
                "AND n.nspname NOT LIKE 'pg\\_%' "
                "AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f') "
                "AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid "
                "AND d.classid = 'pg_class'::regclass AND d.deptype = 'e')"
            )
        )
        return int(count.scalar_one()) == 0

    return _query(_work)


def refuse_other_clients() -> None:
    """A restore replaces everything under who uses the database: an API that runs would go on
    with what was restored. Raises when anybody else is connected to it."""

    async def _work(conn: AsyncConnection) -> dict[str, int]:
        # Without the rights to see it, ``backend_type`` is null; only sessions have a user.
        rows = await conn.execute(
            text(
                "SELECT coalesce(nullif(application_name, ''), 'unnamed'), count(*) "
                "FROM pg_stat_activity WHERE datname = current_database() "
                "AND pid <> pg_backend_pid() AND usesysid IS NOT NULL "
                "AND coalesce(backend_type, 'client backend') = 'client backend' "
                "GROUP BY 1 ORDER BY 1"
            )
        )
        return {name: count for name, count in rows.all()}

    # The server takes a moment to forget the connections this command has just closed.
    until = time.monotonic() + CLOSING_SECONDS
    while others := _query(_work):
        if time.monotonic() >= until:
            break
        time.sleep(0.2)
    if not others:
        return
    named = ", ".join(f"{name} ({count})" for name, count in others.items())
    hint = f" {APPLICATION_NAME!r} is MAGI itself." if APPLICATION_NAME in others else ""
    raise BackupError(
        f"Other clients are connected to the target database: {named}.{hint} Stop the API and "
        "every other MAGI process (with Compose: docker compose stop web api), close the other "
        "clients, then run the restore again. --force does not skip this"
    )


async def _columns(conn: AsyncConnection, table: str) -> set[str]:
    """The columns of a table, none when an older schema does not have it."""
    rows = await conn.execute(
        text(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = :table"
        ),
        {"table": table},
    )
    return set(rows.scalars().all())


def has_users() -> bool:
    """Any account at all, as the first-run setup counts them; False without the table."""

    async def _work(conn: AsyncConnection) -> bool:
        if not await _columns(conn, "users"):
            return False
        return bool((await conn.execute(text("SELECT EXISTS (SELECT 1 FROM users)"))).scalar_one())

    return _query(_work)


async def insert_event(
    conn: AsyncConnection, action: str, details: Mapping[str, Any], *, actor: str = "cli"
) -> None:
    """An audit event of the command line, in plain SQL: the schema may be older
    than this code."""
    columns = await _columns(conn, "audit_events")
    if not {"actor_username", "action", "target_type", "details"} <= columns:
        raise BackupError("The audit log table is missing: cannot record the event")
    await conn.execute(
        text(
            "INSERT INTO audit_events (actor_username, action, target_type, details) "
            "VALUES (:actor, :action, 'backup', CAST(:details AS jsonb))"
        ),
        {"actor": actor, "action": action, "details": json.dumps(dict(details))},
    )


async def revoke_credentials(conn: AsyncConnection) -> dict[str, int]:
    """Revoke every login session and API key; how many per table."""
    revoked: dict[str, int] = {}
    for table, statement in (
        (
            "login_sessions",
            "UPDATE login_sessions SET revoked_at = now() WHERE revoked_at IS NULL",
        ),
        ("api_keys", "UPDATE api_keys SET revoked_at = now() WHERE revoked_at IS NULL"),
    ):
        if "revoked_at" in await _columns(conn, table):
            result = await conn.execute(text(statement))
            revoked[table] = result.rowcount
    return revoked


async def forget_unsent_attachments(conn: AsyncConnection) -> None:
    """Rows of files that were not in the archive (``original_paths``)."""
    if "stored_path" in await _columns(conn, "attachments"):
        await conn.execute(text("DELETE FROM attachments WHERE message_id IS NULL"))


def record_event(action: str, details: Mapping[str, Any]) -> None:
    _query(lambda conn: insert_event(conn, action, details), write=True)


async def close_pending(conn: AsyncConnection, action: str) -> dict[str, int]:
    """What was under way when the archive was made does not go on by itself: it may have been
    done since. Answers are left as interrupted, writes that people had allowed ask again,
    mails are not sent, recovery links do not work, and nothing of a deleted user is purged at
    once. Returns how many of each, for what the schema of the archive has; each has its audit
    event.

    The functions of the application are used on a schema that may be older than this code:
    ``test_restore_pending`` runs them on every revision that has these tables."""
    now = datetime.now(UTC)
    closed: dict[str, int] = {}
    # Never commits: the transaction is the one of ``conn``.
    async with AsyncSession(bind=conn, expire_on_commit=False) as db:
        if await _columns(conn, "message_runs"):
            closed["answers"] = await run_recovery.park_all(db, now)
        if await _columns(conn, "session_tool_approvals"):
            calls, sessions = await run_recovery.withdraw_approvals(db)
            closed["approved_calls"], closed["session_approvals"] = calls, sessions
        if await _columns(conn, "mail_outbox"):
            closed["mails"] = await mail_outbox.discard_unsent(db, now, RESTORED)
        if await _columns(conn, "password_recoveries"):
            closed["recovery_links"] = await recovery.invalidate_all(db, now)
        if await _columns(conn, "user_deletions"):
            closed["purges_postponed"] = await user_deletion.postpone_purges(db, now)
        await db.flush()
    for what, count in closed.items():
        details = {"reason": RESTORED, "closed": what, "count": count}
        await insert_event(conn, action, details, actor="system")
    return closed


@dataclass(frozen=True)
class Finished:
    revoked: dict[str, int]
    closed: dict[str, int] = field(default_factory=dict)


def revoke_and_record(
    action: str, details: Mapping[str, Any], *, keep_pending: bool = False
) -> Finished:
    """After a restore: revoke credentials, drop what the archive leaves out, close what was
    under way (unless ``keep_pending``) and record it, in one transaction."""

    async def _work(conn: AsyncConnection) -> Finished:
        revoked = await revoke_credentials(conn)
        await forget_unsent_attachments(conn)
        await insert_event(conn, action, {**details, "keep_pending": keep_pending})
        return Finished(revoked, {} if keep_pending else await close_pending(conn, action))

    return _query(_work, write=True)


@dataclass(frozen=True)
class Migrations:
    """The revisions this code knows."""

    head: str
    ancestors: dict[str, frozenset[str]]  # revision -> itself and everything before it


def migrations() -> Migrations:
    folder = Path(magi.__file__).resolve().parents[2] / "migrations"
    if not folder.is_dir():
        raise BackupError(f"Migrations not found in {folder}")
    script = ScriptDirectory(str(folder))
    head = script.get_current_head()
    if head is None:
        raise BackupError("This code has no migrations")
    return Migrations(
        head,
        {
            rev.revision: frozenset(
                r.revision for r in script.iterate_revisions(rev.revision, "base")
            )
            for rev in script.walk_revisions()
        },
    )
