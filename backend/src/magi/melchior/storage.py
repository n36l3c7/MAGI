"""Content-addressed storage for original files.

A file lives at ``<data_dir>/originals/<aa>/<bb>/<sha256>``. The path is derived only
from the SHA-256 of the bytes, never from anything the client sent.

Two kinds of row use a file: an imported document and an attachment of a session.
Attachments may be large: they are written here piece by piece (``Incoming``).

A file is removed only through ``file_removals``: asked for in the transaction that deletes
its document or attachment, done after the commit and tried again (at start-up, then every hour)
until it succeeds. While a backup reads the files none is removed (``REMOVALS_LOCK``)."""

import hashlib
import logging
import os
import re
import tempfile
import time
from collections.abc import Iterable
from pathlib import Path

import anyio.to_thread
from sqlalchemy import delete, exists, func, literal_column, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.models import Attachment
from magi.config import get_settings
from magi.db import get_sessionmaker
from magi.melchior.models import Document, FileRemoval

log = logging.getLogger(__name__)

# PostgreSQL advisory lock: shared by who removes a file, exclusive for a backup, which
# needs every file its database dump refers to.
REMOVALS_LOCK = "hashtextextended('magi.originals', 0)"

_SHA256 = re.compile(r"^[0-9a-f]{64}$")

# Files still being received, inside ``originals`` so that they are moved, not copied.
_INCOMING = ".incoming"
# One this old was left by a process that ended while it received it.
_INCOMING_MAX_AGE_SECONDS = 24 * 3600


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def relative_path(digest: str) -> str:
    if not _SHA256.match(digest):
        raise ValueError("Not a SHA-256 digest")
    return f"originals/{digest[:2]}/{digest[2:4]}/{digest}"


def _root() -> Path:
    return get_settings().data_dir.resolve()


def resolve(stored_path: str) -> Path | None:
    """The absolute path of a stored original, or None if it is not a valid stored path."""
    parts = stored_path.split("/")
    if len(parts) != 4 or parts[0] != "originals" or not _SHA256.match(parts[3]):
        return None
    if parts[1] != parts[3][:2] or parts[2] != parts[3][2:4]:
        return None
    root = _root()
    candidate = (root / stored_path).resolve()
    return candidate if candidate.is_relative_to(root) else None


async def lock_path(db: AsyncSession, stored_path: str) -> None:
    """Serialize storing a file for a new document with removing it, until the transaction
    of ``db`` ends."""
    await db.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(f"original:{stored_path}", 0)))
    )


def remove(stored_path: str) -> None:
    """Delete a stored original, if it is there. Blocking: call from a worker thread."""
    path = resolve(stored_path)
    if path is not None:
        path.unlink(missing_ok=True)


async def ask_removal(db: AsyncSession, paths: Iterable[str]) -> None:
    """Have the files removed after the transaction of ``db``, if nothing uses them then."""
    db.add_all(FileRemoval(path=path) for path in sorted(set(paths)))
    await db.flush()


async def abandon(db: AsyncSession, stored_path: str) -> None:
    """Undo the transaction of ``db``, which was to save the row of a file already stored, and
    have the file removed if nothing uses it. Never raises."""
    try:
        await db.rollback()
        await ask_removal(db, [stored_path])
        await db.commit()
    except Exception as exc:
        log.warning("A stored file may have been left behind: %s", type(exc).__name__)


async def run_removals() -> int:
    """Remove the files waiting for it that nothing uses (files are stored by content:
    another document or attachment may have the same). One that cannot be removed now keeps its
    row and does not hold up the others. Returns how many rows were worked off."""
    async with get_sessionmaker()() as db:
        waiting = list(
            (await db.execute(select(FileRemoval.id).order_by(FileRemoval.id))).scalars()
        )
    await anyio.to_thread.run_sync(_clean_incoming)
    done = 0
    for removal_id in waiting:
        try:
            async with get_sessionmaker()() as db:
                free = select(func.pg_try_advisory_xact_lock_shared(literal_column(REMOVALS_LOCK)))
                if not (await db.execute(free)).scalar_one():
                    log.info("A backup is running: files are removed later")
                    break
                path = (
                    await db.execute(
                        select(FileRemoval.path)
                        .where(FileRemoval.id == removal_id)
                        .with_for_update(skip_locked=True)
                    )
                ).scalar_one_or_none()
                if path is None:  # another process has it
                    continue
                # An import of the same bytes must not rely on a file about to go.
                await lock_path(db, path)
                # access: internal — whether any document at all uses the file; only acted on
                used = select(
                    or_(
                        exists().where(Document.original_path == path),
                        exists().where(Attachment.stored_path == path),
                    )
                )
                if not (await db.execute(used)).scalar_one():
                    await anyio.to_thread.run_sync(remove, path)
                await db.execute(delete(FileRemoval).where(FileRemoval.id == removal_id))
                await db.commit()
                done += 1
        except Exception as exc:
            log.warning("An original file could not be removed yet: %s", type(exc).__name__)
    return done


def store(data: bytes) -> tuple[str, str]:
    """Write ``data`` (if not already stored). Returns ``(sha256, stored_path)``.

    Blocking: call from a worker thread.
    """
    digest = sha256_hex(data)
    stored = relative_path(digest)
    target = _root() / stored
    if target.exists():
        return digest, stored
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".upload-")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp_name, target)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise
    return digest, stored


class Incoming:
    """A file being received: written and hashed piece by piece, never held in memory.
    Blocking: call from a worker thread. Ends with ``keep`` or ``discard``."""

    def __init__(self) -> None:
        folder = _root() / "originals" / _INCOMING
        folder.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(dir=folder, prefix="upload-")
        self.path = Path(name)
        self.size = 0
        self._handle = os.fdopen(fd, "wb")
        self._hash = hashlib.sha256()

    def write(self, data: bytes) -> None:
        self._handle.write(data)
        self._hash.update(data)
        self.size += len(data)

    def close(self) -> None:
        self._handle.close()

    @property
    def digest(self) -> str:
        return self._hash.hexdigest()

    def keep(self) -> str:
        """Move the file to its place, unless it is stored already; its stored path. Hold
        ``lock_path`` meanwhile."""
        self.close()
        stored = relative_path(self.digest)
        target = _root() / stored
        if target.exists():
            self.discard()
            return stored
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(self.path, target)
        return stored

    def discard(self) -> None:
        self.close()
        self.path.unlink(missing_ok=True)


def _clean_incoming() -> None:
    folder = _root() / "originals" / _INCOMING
    if not folder.is_dir():
        return
    oldest = time.time() - _INCOMING_MAX_AGE_SECONDS
    for path in folder.iterdir():
        try:
            if path.stat().st_mtime < oldest:
                path.unlink()
        except OSError:  # in use, or removed by another process
            continue
