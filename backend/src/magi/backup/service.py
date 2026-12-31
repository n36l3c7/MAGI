"""The three operations: create, verify and restore a backup."""

import json
import os
import secrets
import shutil
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from magi.backup import archive, database
from magi.backup.errors import BackupError
from magi.backup.guard import MARKER, interrupted_restore
from magi.config import get_settings


def _left_behind(data_dir: Path) -> list[str]:
    """The folders that restores which did not finish left in the data directory, as their
    marker names them: of no use once a restore is done."""
    try:
        state = json.loads((data_dir / MARKER).read_text(encoding="utf-8"))
        named = [state["previous"], state["staging"], *state.get("left", [])]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    # They are deleted: nothing but what a restore makes, whatever the file says.
    return [
        str(data_dir / Path(str(name)).name)
        for name in named
        if name and Path(str(name)).name.startswith((_PREVIOUS, _STAGING))
    ]


def _write_marker(data_dir: Path, state: dict[str, Any]) -> None:
    partial = data_dir / f"{MARKER}.tmp"
    with partial.open("w", encoding="utf-8") as handle:
        json.dump(state, handle)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(partial, data_dir / MARKER)


# Folders of a restore in the data directory: the files it replaces, and its work.
_PREVIOUS = ".originals-previous-"
_STAGING = ".restore-"


def create(
    out: Path, *, passphrase: bytes | None, force: bool = False, pg_dump: str | None = None
) -> archive.Manifest:
    """Dump the database, then add the original files. ``out`` appears only when complete."""
    data_dir = get_settings().data_dir.resolve()
    out = out.resolve()
    if out.is_dir():
        raise BackupError(f"{out} is a directory")
    if out.exists() and not force:
        raise BackupError(f"{out} already exists (use --force to overwrite)")
    if out.is_relative_to(data_dir / archive.ORIGINALS):
        raise BackupError("The archive cannot be written among the original files")
    program = database.find_program("pg_dump", pg_dump)
    head = database.current_head()
    if head is None:
        raise BackupError("The database has not been migrated: nothing to back up")
    try:
        # No original is removed until the files are read. Only those a document used before
        # or after the dump are taken, so every file the dump refers to is there, and none of
        # a document deleted earlier.
        with (
            database.originals_kept(),
            tempfile.TemporaryDirectory(prefix="magi-backup-") as work,
        ):
            dump = Path(work) / archive.DUMP
            originals = database.original_paths()
            database.dump(program, dump)
            originals |= database.original_paths()
            # mkstemp creates the file readable by its owner only.
            fd, partial = tempfile.mkstemp(dir=out.parent, prefix=".magi-backup-")
            try:
                with os.fdopen(fd, "wb") as handle:
                    manifest = archive.write(
                        handle,
                        dump=dump,
                        data_dir=data_dir,
                        originals=originals,
                        alembic_head=head,
                        passphrase=passphrase,
                    )
                    handle.flush()
                    os.fsync(handle.fileno())
                # It exports every document: no archive without its audit event.
                database.record_event(
                    "backup.created",
                    {
                        "alembic_head": head,
                        "files": len(manifest.files),
                        "encrypted": passphrase is not None,
                    },
                )
                if out.exists() and not force:
                    raise BackupError(f"{out} already exists (use --force to overwrite)")
                os.replace(partial, out)
            finally:
                Path(partial).unlink(missing_ok=True)
    except OSError as exc:
        raise BackupError(f"Cannot write the backup: {exc.strerror or exc}") from exc
    return manifest


def verify(source: Path, *, passphrase: bytes | None) -> archive.Manifest:
    """Check the whole archive without writing anything."""
    return archive.read(source, passphrase=passphrase)


@dataclass
class Restored:
    manifest: archive.Manifest
    needs_upgrade: bool
    code_head: str
    revoked: dict[str, int]
    closed: dict[str, int]  # what was under way and does not go on by itself
    leftover: Path | None = None  # previous originals that could not be deleted


def _has_files(folder: Path) -> bool:
    return any(names for _, _, names in os.walk(folder))


def _check_target(head: str, *, force: bool, originals: Path) -> tuple[bool, str]:
    """Every reason to refuse, before anything changes. Returns whether the database
    is empty, and the head of this code."""
    known = database.migrations()
    if head not in known.ancestors:
        raise BackupError(
            f"The archive is at database revision {head!r}, unknown to this version of MAGI "
            "(made by a newer one?): update MAGI first"
        )
    empty = database.is_empty()
    if not empty:
        if not force:
            raise BackupError("The target database is not empty (use --force to replace it)")
        current = database.current_head()
        if current is not None and current != head:
            if current not in known.ancestors or head in known.ancestors[current]:
                raise BackupError(
                    f"The target database is at revision {current!r}, newer than the archive: "
                    "drop and recreate the database, then restore into the empty one"
                )
    if _has_files(originals) and not force:
        raise BackupError(f"{originals} is not empty (use --force to replace it)")
    return empty, known.head


def _undo_swap(staged: Path, originals: Path, previous: Path) -> None:
    if not staged.exists() and originals.exists():
        originals.rename(staged)
    if previous.exists():
        previous.rename(originals)


def _replace(
    program: str,
    work: Path,
    data_dir: Path,
    manifest: archive.Manifest,
    *,
    clean: bool,
    keep_pending: bool,
) -> tuple[database.Finished, Path | None]:
    """Swap the original files, then restore the database, the all-or-nothing step: when
    it fails the files are swapped back."""
    originals = data_dir / archive.ORIGINALS
    staged = work / "data" / archive.ORIGINALS
    archive.private_dirs(work, ["data", archive.ORIGINALS])
    previous = data_dir / f"{_PREVIOUS}{secrets.token_hex(8)}"
    had_previous = originals.exists()
    marker = data_dir / MARKER
    # Of an earlier restore that did not finish: this one takes its place.
    earlier = marker.read_bytes() if marker.exists() else None
    left = _left_behind(data_dir)
    state: dict[str, Any] = {
        "started": datetime.now(UTC).isoformat(timespec="seconds"),
        "previous": str(previous) if had_previous else None,
        "staging": str(work),
        "step": "database",
        "left": left,
    }
    _write_marker(data_dir, state)
    try:
        if had_previous:
            originals.rename(previous)
        staged.rename(originals)
        database.restore(program, work / archive.DUMP, clean=clean)
    except BaseException as exc:
        try:
            _undo_swap(staged, originals, previous)
        except OSError as undo:
            raise BackupError(
                f"Restore failed ({exc}) and the original files could not be put back "
                f"({undo.strerror}): the previous original files are in {previous}. "
                "The database was not changed"
            ) from exc
        if not isinstance(exc, Exception):
            # Interrupted: the database may have been restored. The marker stays.
            raise
        if earlier is None:
            marker.unlink(missing_ok=True)
        else:
            marker.write_bytes(earlier)
        where = f"the previous original files are in {originals}" if had_previous else "no files"
        raise BackupError(f"{exc}\nRestore failed, nothing was changed ({where})") from exc
    kept = f"; the previous original files are in {previous}" if had_previous else ""
    try:
        _write_marker(data_dir, {**state, "step": "revoke"})
        # Somebody may have connected during the load.
        database.refuse_other_clients()
        finished = database.revoke_and_record(
            "backup.restored",
            {
                "archive_created_at": manifest.created_at,
                "archive_alembic_head": manifest.alembic_head,
                "archive_app_version": manifest.app_version,
            },
            keep_pending=keep_pending,
        )
    except Exception as exc:
        # The marker stays: MAGI does not start (``guard``).
        raise BackupError(
            f"Database and files were restored, but sessions and API keys could NOT be "
            f"revoked, nor pending work closed ({exc}). MAGI does not start until "
            f"the restore is run again to the end with --force{kept}"
        ) from exc
    marker.unlink(missing_ok=True)
    for folder in left:
        shutil.rmtree(folder, ignore_errors=True)
    if had_previous:
        shutil.rmtree(previous, ignore_errors=True)
    return finished, previous if previous.exists() else None


def restore(
    source: Path,
    *,
    passphrase: bytes | None,
    force: bool = False,
    pg_restore: str | None = None,
    keep_pending: bool = False,
) -> Restored:
    """Verify, check the target, then replace the original files and the database. With
    ``force`` also after a restore that did not finish, whose place it takes.
    ``keep_pending``: what was under way goes on when MAGI starts."""
    program = database.find_program("pg_restore", pg_restore)
    data_dir = get_settings().data_dir.resolve()
    if not force and (interrupted := interrupted_restore(data_dir)):
        raise BackupError(interrupted)
    originals = data_dir / archive.ORIGINALS
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        # Inside the data directory: same volume, so the renames are atomic.
        with tempfile.TemporaryDirectory(dir=data_dir, prefix=_STAGING) as work:
            manifest = archive.read(source, passphrase=passphrase, into=Path(work))
            empty, code_head = _check_target(
                manifest.alembic_head, force=force, originals=originals
            )
            database.refuse_other_clients()
            finished, leftover = _replace(
                program,
                Path(work),
                data_dir,
                manifest,
                clean=not empty,
                keep_pending=keep_pending,
            )
    except OSError as exc:
        raise BackupError(f"Restore failed: {exc.strerror or exc}") from exc
    return Restored(
        manifest,
        manifest.alembic_head != code_head,
        code_head,
        finished.revoked,
        finished.closed,
        leftover,
    )
