"""Command line administration.

Usage::

    python -m magi.cli create-admin --username <name>
    python -m magi.cli reset-password --username <name>
    python -m magi.cli unlock --username <name>
    python -m magi.cli rotate-secret-key
    python -m magi.cli reindex --all | --document <id>
    python -m magi.cli reindex-entities --all | --document <id>
    python -m magi.cli eval run [--label <text>] [--provider <id>]
                                [--mode retrieval|answer] [--model <name>]
    python -m magi.cli eval export <file>
    python -m magi.cli eval import <file>
    python -m magi.cli backup <out> [--passphrase-file <file>] [--force]
    python -m magi.cli backup-verify <in> [--passphrase-file <file>]
    python -m magi.cli restore <in> [--passphrase-file <file>] [--force]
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
from typing import Any

import anyio
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from magi.backup import cli as backup_cli
from magi.balthasar.adapters import register_all
from magi.balthasar.registry import registry
from magi.casper import audit, auth_service, instance_settings, key_rotation, permissions
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.models import Role, User
from magi.config import ConfigurationError, get_settings
from magi.db import dispose_engine, make_engine
from magi.melchior import evaluation, indexer, rerank
from magi.melchior.embedding import EmbeddingRunner
from magi.melchior.eval_models import EvalCase, EvalRun, EvalRunStatus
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
    """Set a new password that must be changed at next login; revoke all sessions
    and API keys. Commits."""
    user = await _get_user(db, username)
    try:
        await auth_service.set_password(user, password, must_change=True)
    except auth_service.AuthServiceError as exc:
        raise CliError(exc.message) from exc
    now = datetime.now(UTC)
    user.failed_logins = 0
    user.locked_until = None
    await auth_service.revoke_user_sessions(db, user.id, now)
    await auth_service.revoke_user_keys(
        db, user.id, None, now, reason="password_reset", actor_username=CLI_ACTOR
    )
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


async def rotate_secret_key(db: AsyncSession) -> key_rotation.Rotated:
    """Encrypt every stored secret with ``MAGI_SECRET_KEY`` again. All or nothing."""
    if get_settings().secret_key_previous is None:
        raise CliError(
            "MAGI_SECRET_KEY_PREVIOUS is not set: put the old key there and the new one in "
            "MAGI_SECRET_KEY"
        )
    try:
        done = await key_rotation.rotate(db)
    except key_rotation.RotationError as exc:
        await db.rollback()
        raise CliError(f"{exc}; nothing was changed") from exc
    audit.record(
        db,
        None,
        AuditAction.ENCRYPTION_KEY_ROTATED,
        AuditTarget.SETTINGS,
        None,
        {
            "providers": done.providers,
            "authenticators": done.authenticators,
            "integrations": done.integrations,
        },
        actor_username=CLI_ACTOR,
        at=datetime.now(UTC),
    )
    await db.commit()
    return done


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


METRIC_COLUMNS = ("recall_at_5", "recall_at_10", "mrr", "off_topic_rejection")


def metrics_table(metrics: dict[str, Any]) -> str:
    """The metrics of a run as a table: one row for everything, one per kind."""

    def cell(value: object) -> str:
        return "-" if value is None else f"{float(value):.2f}"  # type: ignore[arg-type]

    rows = [("overall", metrics["overall"]), *sorted(metrics.get("by_kind", {}).items())]
    header = ["scope", "cases", *METRIC_COLUMNS]
    body = [[name, str(m["cases"]), *(cell(m.get(c)) for c in METRIC_COLUMNS)] for name, m in rows]
    widths = [max(len(r[i]) for r in [header, *body]) for i in range(len(header))]
    return "\n".join(
        "  ".join(v.ljust(w) for v, w in zip(r, widths, strict=True)).rstrip()
        for r in [header, *body]
    )


async def eval_export(db: AsyncSession) -> str:
    """Every case as YAML, expected documents limited to live shared ones; facts
    and notes that restate another one are left out."""
    rows = list(
        (await db.execute(select(EvalCase).order_by(EvalCase.created_at, EvalCase.id))).scalars()
    )
    live = await evaluation.shared_live_ids(db, [d for r in rows for d in r.expected_document_ids])
    bodies = [
        evaluation.CaseBody.model_construct(**evaluation.shown_fields(r, live)[0]) for r in rows
    ]
    return evaluation.dump_cases(bodies)


async def eval_import(db: AsyncSession, raw: bytes) -> int:
    """Add the cases of a YAML file, all or none. Commits; returns how many."""
    try:
        bodies = await evaluation.parse_cases(raw)
        await evaluation.check_references(
            db,
            [c for b in bodies for c in b.collection_ids],
            [d for b in bodies for d in b.expected_document_ids],
        )
    except evaluation.EvaluationError as exc:
        raise CliError(exc.message) from exc
    for body in bodies:
        db.add(EvalCase(**evaluation.case_values(body)))
    audit.record(
        db,
        None,
        AuditAction.EVALUATION_CASES_IMPORTED,
        AuditTarget.EVALUATION_CASE,
        None,
        {"imported": len(bodies)},
        actor_username=CLI_ACTOR,
        at=datetime.now(UTC),
    )
    await db.commit()
    return len(bodies)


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
    engine = make_engine()
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            await action(db)
    finally:
        await engine.dispose()


async def _reindex_entities(document_id: uuid.UUID | None) -> None:
    engine = make_engine()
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


async def _eval_command(args: argparse.Namespace) -> int:
    engine = make_engine()
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        if args.eval_command == "run":
            # The runner opens its own sessions: point it at this engine.
            async with maker() as db:
                run, case_ids = await _start_eval(
                    db, args.label, args.provider, args.mode, args.model
                )
            try:
                done = await evaluation.execute_run(run.id, case_ids, maker=maker)
            finally:
                rerank.close_runner()
                await registry.aclose()
                await dispose_engine()
            if done.status != EvalRunStatus.DONE.value:
                raise CliError(f"The run ended {done.status} ({done.error})")
            print(f"Run {done.id} done.")
            print(metrics_table(done.metrics or {}))
            for name, value in (done.metrics or {}).get("answer", {}).items():
                print(f"{name:<16}{'-' if value is None else value}")
        elif args.eval_command == "export":
            async with maker() as db:
                text = await eval_export(db)
            await anyio.Path(args.file).write_text(text, encoding="utf-8")
            print(f"Cases written to {args.file}.")
        else:
            try:
                raw = await anyio.Path(args.file).read_bytes()
            except OSError as exc:
                raise CliError(f"Cannot read {args.file}: {exc.strerror}") from exc
            async with maker() as db:
                count = await eval_import(db, raw)
            print(f"{count} case(s) imported.")
    finally:
        await engine.dispose()
    return 0


async def _start_eval(
    db: AsyncSession,
    label: str | None,
    provider: str | None,
    mode: evaluation.Mode,
    model: str | None,
) -> tuple[EvalRun, list[uuid.UUID]]:
    # What an administrator set in the web app (the judge, the search tuning) counts here too.
    await instance_settings.load(db)
    if mode == "answer":
        register_all(registry)
    try:
        run, case_ids = await evaluation.create_run(
            db,
            label=label,
            provider_id=provider,
            case_ids=None,
            started_by=None,
            now=datetime.now(UTC),
            mode=mode,
            model=model,
        )
    except evaluation.EvaluationError as exc:
        raise CliError(exc.message) from exc
    audit.record(
        db,
        None,
        AuditAction.EVALUATION_RUN_STARTED,
        AuditTarget.EVALUATION_RUN,
        run.id,
        evaluation.audit_details(run, len(case_ids)),
        actor_username=CLI_ACTOR,
        at=datetime.now(UTC),
    )
    await db.commit()
    return run, case_ids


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
    sub.add_parser(
        "rotate-secret-key",
        help="Encrypt stored secrets with MAGI_SECRET_KEY (old key: MAGI_SECRET_KEY_PREVIOUS)",
    )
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
    eval_cmd = sub.add_parser("eval", help="Evaluation: run, export or import cases")
    eval_sub = eval_cmd.add_subparsers(dest="eval_command", required=True)
    eval_run_cmd = eval_sub.add_parser("run", help="Evaluate every enabled case and print metrics")
    eval_run_cmd.add_argument("--label", default=None)
    eval_run_cmd.add_argument("--provider", default=None, help="Apply this provider's AT Field")
    eval_run_cmd.add_argument(
        "--mode",
        choices=["retrieval", "answer"],
        default="retrieval",
        help="answer: also write answers with --provider and --model and have them judged",
    )
    eval_run_cmd.add_argument("--model", default=None)
    eval_sub.add_parser("export", help="Write the cases to a YAML file").add_argument("file")
    eval_sub.add_parser("import", help="Add the cases of a YAML file").add_argument("file")
    backup_cli.register(sub)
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
        elif args.command == "rotate-secret-key":
            rotated: list[key_rotation.Rotated] = []

            async def _rotate(db: AsyncSession) -> None:
                rotated.append(await rotate_secret_key(db))

            asyncio.run(_with_session(_rotate))
            print(
                f"{rotated[0].providers} provider credential(s), "
                f"{rotated[0].authenticators} authenticator(s) and "
                f"{rotated[0].integrations} integration credential(s) encrypted with the new key. "
                "MAGI_SECRET_KEY_PREVIOUS can be removed."
            )
        elif args.command == "reindex":
            box: list[int] = []

            async def _queue(db: AsyncSession) -> None:
                box.append(await reindex(db, None if args.all else args.document))

            asyncio.run(_with_session(_queue))
            print(f"{box[0]} document(s) queued for indexing.")
        elif args.command == "reindex-entities":
            asyncio.run(_reindex_entities(None if args.all else args.document))
        elif args.command == "eval":
            return asyncio.run(_eval_command(args))
        elif args.command in backup_cli.COMMANDS:
            return backup_cli.run(args)
    except CliError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except ConfigurationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
