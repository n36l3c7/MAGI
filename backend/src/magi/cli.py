"""Command line administration.

Usage::

    python -m magi.cli create-admin --username <name>
    python -m magi.cli reset-password --username <name>
    python -m magi.cli unlock --username <name>
    python -m magi.cli reindex --all | --document <id>
    python -m magi.cli reindex-entities --all | --document <id>
"""

import argparse
import asyncio
import getpass
import os
import sys
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from magi.casper import audit, auth_service, permissions
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.models import Role, User
from magi.config import ConfigurationError, get_settings
from magi.melchior import indexer
from magi.melchior.embedding import EmbeddingRunner
from magi.melchior.models import Document

ADMIN_PASSWORD_ENV = "MAGI_ADMIN_PASSWORD"  # noqa: S105
CLI_ACTOR = "cli"


class CliError(Exception):
    """A user-facing error; the message is printed and the exit code is 1."""


async def create_admin(
    db: AsyncSession, username: str, password: str, *, display_name: str | None = None
) -> User:
    """Create an active admin with the system admin role. Commits."""
    username = username.strip()
    if not username:
        raise CliError("Username must not be empty")
    if await auth_service.get_user_by_username(db, username) is not None:
        raise CliError(f"User {username!r} already exists")
    role = (await db.execute(select(Role).where(Role.is_admin_role))).scalar_one_or_none()
    if role is None:
        raise CliError("System admin role not found; run the database migrations first")
    missing = permissions.ADMIN_LOCKED_PERMISSIONS - set(role.permissions)
    if missing:
        raise CliError("System admin role lacks required permissions: " + ", ".join(missing))

    user = User(
        username=username,
        display_name=display_name or username,
        role_id=role.id,
        is_active=True,
        must_change_password=False,
    )
    try:
        await auth_service.set_password(user, password, must_change=False)
    except auth_service.AuthServiceError as exc:
        raise CliError(exc.message) from exc
    db.add(user)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise CliError(f"User {username!r} already exists") from exc
    audit.record(
        db,
        None,
        AuditAction.USER_CREATED,
        AuditTarget.USER,
        user.id,
        {"username": user.username, "role": role.name},
        actor_username=CLI_ACTOR,
        at=datetime.now(UTC),
    )
    await db.commit()
    return user


async def _get_user(db: AsyncSession, username: str) -> User:
    user = await auth_service.get_user_by_username(db, username, for_update=True)
    if user is None:
        raise CliError(f"User {username.strip()!r} does not exist")
    return user


async def reset_password(db: AsyncSession, username: str, password: str) -> User:
    """Set a new password that must be changed at next login; revoke all sessions. Commits."""
    user = await _get_user(db, username)
    try:
        await auth_service.set_password(user, password, must_change=True)
    except auth_service.AuthServiceError as exc:
        raise CliError(exc.message) from exc
    now = datetime.now(UTC)
    user.failed_logins = 0
    user.locked_until = None
    await auth_service.revoke_user_sessions(db, user.id, now)
    audit.record(
        db,
        None,
        AuditAction.PASSWORD_RESET,
        AuditTarget.USER,
        user.id,
        actor_username=CLI_ACTOR,
        at=now,
    )
    await db.commit()
    return user


async def unlock(db: AsyncSession, username: str) -> User:
    """Clear the failed-login counter and any lockout. Commits."""
    user = await _get_user(db, username)
    now = datetime.now(UTC)
    was_locked = auth_service.is_locked(user, now)
    user.failed_logins = 0
    user.locked_until = None
    audit.record(
        db,
        None,
        AuditAction.USER_UNLOCKED,
        AuditTarget.USER,
        user.id,
        {"was_locked": was_locked},
        actor_username=CLI_ACTOR,
        at=now,
    )
    await db.commit()
    return user


async def reindex(db: AsyncSession, document_id: uuid.UUID | None) -> int:
    """Queue live documents (all, or one) for indexing. Commits; returns how many."""
    doc: Document | None = None
    if document_id is not None:
        # access: internal — operator command run on the server, no user identity involved
        doc = (
            await db.execute(
                select(Document).where(Document.id == document_id, Document.deleted_at.is_(None))
            )
        ).scalar_one_or_none()
        if doc is None:
            raise CliError(f"Document {document_id} does not exist")
    queued = await indexer.queue_reindex(db, document_id)
    now = datetime.now(UTC)
    if doc is not None and queued:
        audit.record(
            db,
            None,
            AuditAction.DOCUMENT_REINDEX_REQUESTED,
            AuditTarget.DOCUMENT,
            document_id,
            actor_username=CLI_ACTOR,
            at=now,
            personal=doc.visibility == "personal",
        )
    elif document_id is None:
        audit.record(
            db,
            None,
            AuditAction.DOCUMENT_REINDEX_REQUESTED,
            AuditTarget.DOCUMENT,
            None,
            {"all": True, "queued": queued},
            actor_username=CLI_ACTOR,
            at=now,
            personal=False,
        )
    await db.commit()
    return queued


REEXTRACT_BATCH = 100


@dataclass
class ReextractReport:
    documents: int = 0
    updated: int = 0
    skipped: int = 0
    mismatched: int = 0


async def reindex_entities(
    maker: async_sessionmaker[AsyncSession],
    document_id: uuid.UUID | None,
    *,
    runner: EmbeddingRunner | None = None,
    batch: int = REEXTRACT_BATCH,
    progress: Callable[[str], None] = print,
) -> ReextractReport:
    """Run entity extraction again over the current versions of indexed documents (all,
    or one), without embedding. Idempotent; works in batches and reports progress."""
    report = ReextractReport()
    if document_id is not None:
        async with maker() as db:
            # access: internal — operator command run on the server, no user identity
            exists_ = (
                await db.execute(
                    select(Document.id).where(
                        Document.id == document_id, Document.deleted_at.is_(None)
                    )
                )
            ).scalar_one_or_none()
        if exists_ is None:
            raise CliError(f"Document {document_id} does not exist")
        targets: list[uuid.UUID] | None = [document_id]
    else:
        targets = None
    after: uuid.UUID | None = None
    while True:
        if targets is not None:
            ids, targets = targets, []
        else:
            async with maker() as db:
                ids = await indexer.reextract_candidates(db, after=after, limit=batch)
        if not ids:
            break
        for did in ids:
            outcome = await indexer.reextract_entities(did, sessionmaker=maker, runner=runner)
            report.documents += 1
            if outcome is indexer.ReextractOutcome.UPDATED:
                report.updated += 1
            elif outcome is indexer.ReextractOutcome.MISMATCH:
                report.mismatched += 1
            else:
                report.skipped += 1
        after = ids[-1]
        progress(
            f"{report.documents} document(s) processed: {report.updated} updated, "
            f"{report.skipped} skipped, {report.mismatched} to reindex"
        )
    return report


def _read_password() -> str:
    from_env = os.environ.get(ADMIN_PASSWORD_ENV)
    if from_env:
        return from_env
    if not sys.stdin.isatty():
        raise CliError(f"No terminal for the password prompt; set {ADMIN_PASSWORD_ENV}")
    first = getpass.getpass("Password: ")
    second = getpass.getpass("Repeat password: ")
    if first != second:
        raise CliError("Passwords do not match")
    return first


async def _with_session(
    action: Callable[[AsyncSession], Awaitable[object]],
) -> None:
    engine = create_async_engine(get_settings().async_database_url)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            await action(db)
    finally:
        await engine.dispose()


async def _reindex_entities(document_id: uuid.UUID | None) -> None:
    engine = create_async_engine(get_settings().async_database_url)
    try:
        report = await reindex_entities(
            async_sessionmaker(engine, expire_on_commit=False), document_id
        )
    finally:
        await engine.dispose()
    print(f"Done: {report.updated} of {report.documents} document(s) updated.")
    if report.mismatched:
        print(
            f"{report.mismatched} document(s) no longer match their chunks: run `reindex` for them."
        )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m magi.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create-admin", help="Create an administrator account")
    create.add_argument("--username", required=True)
    create.add_argument("--display-name", default=None)
    reset = sub.add_parser(
        "reset-password", help="Set a temporary password (changed at next login)"
    )
    reset.add_argument("--username", required=True)
    unlock_cmd = sub.add_parser("unlock", help="Clear a login lockout")
    unlock_cmd.add_argument("--username", required=True)
    reindex_cmd = sub.add_parser("reindex", help="Queue documents for indexing")
    target = reindex_cmd.add_mutually_exclusive_group(required=True)
    target.add_argument("--all", action="store_true", help="Every live document")
    target.add_argument("--document", type=uuid.UUID, help="One document id")
    entities_cmd = sub.add_parser(
        "reindex-entities",
        help="Extract entities again from indexed documents, without re-embedding",
    )
    entities_target = entities_cmd.add_mutually_exclusive_group(required=True)
    entities_target.add_argument("--all", action="store_true", help="Every indexed document")
    entities_target.add_argument("--document", type=uuid.UUID, help="One document id")
    args = parser.parse_args(argv)

    try:
        get_settings()  # fail fast on invalid configuration
        if args.command == "create-admin":
            password = _read_password()
            asyncio.run(
                _with_session(
                    lambda db: create_admin(
                        db, args.username, password, display_name=args.display_name
                    )
                )
            )
            print(f"Admin {args.username!r} created.")
        elif args.command == "reset-password":
            password = _read_password()
            asyncio.run(_with_session(lambda db: reset_password(db, args.username, password)))
            print(f"Password of {args.username!r} reset; it must be changed at next login.")
        elif args.command == "unlock":
            asyncio.run(_with_session(lambda db: unlock(db, args.username)))
            print(f"User {args.username!r} unlocked.")
        elif args.command == "reindex":
            box: list[int] = []

            async def _queue(db: AsyncSession) -> None:
                box.append(await reindex(db, None if args.all else args.document))

            asyncio.run(_with_session(_queue))
            print(f"{box[0]} document(s) queued for indexing.")
        elif args.command == "reindex-entities":
            asyncio.run(_reindex_entities(None if args.all else args.document))
    except CliError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except ConfigurationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
