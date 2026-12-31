"""The ``backup``, ``backup-verify`` and ``restore`` subcommands of ``magi.cli``."""

import argparse
import sys
from pathlib import Path
from typing import Any

from magi.backup import archive, crypto, database, guard, service
from magi.backup.errors import BackupError
from magi.casper import user_deletion
from magi.config import get_settings

COMMANDS = ("backup", "backup-verify", "restore")


def register(sub: "argparse._SubParsersAction[Any]") -> None:
    backup = sub.add_parser("backup", help="Write the database and original files to an archive")
    backup.add_argument("out", type=Path)
    backup.add_argument("--force", action="store_true", help="Overwrite OUT")
    backup.add_argument("--pg-dump", help="Path of the pg_dump program")
    verify = sub.add_parser("backup-verify", help="Check an archive without restoring it")
    verify.add_argument("source", type=Path, metavar="IN")
    restore = sub.add_parser("restore", help="Restore an archive (stop the application first)")
    restore.add_argument("source", type=Path, metavar="IN")
    restore.add_argument(
        "--force", action="store_true", help="Replace a non-empty database and original files"
    )
    restore.add_argument(
        "--keep-pending",
        action="store_true",
        help="Let answers, approvals, e-mails and recovery links under way go on: only to move an "
        "instance that was stopped before the backup",
    )
    restore.add_argument("--pg-restore", help="Path of the pg_restore program")
    for parser in (backup, verify, restore):
        parser.add_argument(
            "--passphrase-file", type=Path, help="Encrypt or decrypt with the passphrase in FILE"
        )


def _summary(manifest: archive.Manifest) -> str:
    size = manifest.dump.size + sum(e.size for e in manifest.files.values())
    return (
        f"created {manifest.created_at}, MAGI {manifest.app_version}, "
        f"database revision {manifest.alembic_head}, {len(manifest.files)} original file(s), "
        f"{size} bytes"
    )


def warn_without_users() -> None:
    """With no account, the first visitor of the web application becomes administrator."""
    try:
        if database.has_users():
            return
    except BackupError as exc:
        print(f"warning: could not check that an account exists: {exc}", file=sys.stderr)
        return
    print(
        "WARNING: the restored database has no users. MAGI has no administrator and whoever "
        "opens it first can create one. Create it now, before starting the web application: "
        "python -m magi.cli create-admin --username admin (with Compose: docker compose run "
        "--rm api python -m magi.cli create-admin --username admin)",
        file=sys.stderr,
    )


def run(args: argparse.Namespace) -> int:
    try:
        passphrase = (
            None if args.passphrase_file is None else crypto.read_passphrase(args.passphrase_file)
        )
        if args.command == "backup":
            if warning := guard.interrupted_restore(get_settings().data_dir.resolve()):
                print(f"warning: {warning}", file=sys.stderr)
            manifest = service.create(
                args.out, passphrase=passphrase, force=args.force, pg_dump=args.pg_dump
            )
            print(f"Backup written to {args.out}: {_summary(manifest)}.")
            if passphrase is None:
                print("The archive is not encrypted: protect it, it holds every document.")
        elif args.command == "backup-verify":
            manifest = service.verify(args.source, passphrase=passphrase)
            print(f"Archive is intact: {_summary(manifest)}.")
        else:
            done = service.restore(
                args.source,
                passphrase=passphrase,
                force=args.force,
                pg_restore=args.pg_restore,
                keep_pending=args.keep_pending,
            )
            print(f"Restored: {_summary(done.manifest)}.")
            print(
                "WARNING: accounts, passwords, roles and MFA are as of the archive date "
                f"({done.manifest.created_at}). Everybody must sign in again: "
                f"{done.revoked.get('login_sessions', 0)} session(s) and "
                f"{done.revoked.get('api_keys', 0)} API key(s) were revoked. "
                "Check for accounts disabled since that date. Sharing, visibility and Nik "
                "operations are as of then too: check what was unshared, made personal or "
                "switched off since."
            )
            if args.keep_pending:
                print(
                    "WARNING: answers, approvals, e-mails and recovery links that were under way "
                    "go on when MAGI starts. What was done after the archive may be done again."
                )
            else:
                print(
                    f"Closed: {done.closed.get('answers', 0)} answer(s) under way, "
                    f"{done.closed.get('approved_calls', 0)} approved change(s) not made, "
                    f"{done.closed.get('session_approvals', 0)} approval(s) for a session, "
                    f"{done.closed.get('mails', 0)} e-mail(s) not sent, "
                    f"{done.closed.get('recovery_links', 0)} recovery link(s). "
                    "Who asked can continue an answer. "
                    f"{done.closed.get('purges_postponed', 0)} deleted user(s) due to be purged "
                    f"are kept {user_deletion.KEPT_AFTER_RESTORE.days} more days."
                )
            if done.leftover is not None:
                print(
                    f"warning: delete the previous original files in {done.leftover}",
                    file=sys.stderr,
                )
            if done.needs_upgrade:
                print(
                    f"The archive is older than this code (revision {done.code_head}): "
                    "run `alembic upgrade head` before starting MAGI."
                )
            warn_without_users()
    except BackupError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0
