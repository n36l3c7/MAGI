"""The archive: a tar holding ``db.dump``, ``data/originals/**`` and ``manifest.json``.

The manifest is written last, with the size and SHA-256 of every other member, so that
files are hashed while they are streamed. Nothing is extracted with ``tarfile``'s own
extraction: member names and types are checked and files are created one by one.
"""

import hashlib
import io
import json
import os
import tarfile
from collections.abc import Callable, Container, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO, cast

from magi import __version__
from magi.backup import crypto
from magi.backup.errors import BackupError

FORMAT_VERSION = 1
MANIFEST = "manifest.json"
DUMP = "db.dump"
ORIGINALS = "originals"
DATA_PREFIX = f"data/{ORIGINALS}/"
_BLOCK = 1024 * 1024
_MANIFEST_LIMIT = 256 * 1024 * 1024


@dataclass(frozen=True)
class Entry:
    size: int
    sha256: str


@dataclass
class Manifest:
    app_version: str
    alembic_head: str
    created_at: str
    dump: Entry
    files: dict[str, Entry] = field(default_factory=dict)


class _Hashing:
    """A file object that hashes what is read from it."""

    def __init__(self, raw: BinaryIO) -> None:
        self._raw = raw
        self.digest = hashlib.sha256()

    def read(self, size: int = -1) -> bytes:
        data = self._raw.read(size)
        self.digest.update(data)
        return data


def original_files(data_dir: Path, wanted: Container[str]) -> Iterator[tuple[str, Path]]:
    """``(archive name, path)`` of the stored originals among ``wanted`` (as
    ``Document.original_path``). Any other file on the disk belongs to no document: it is
    waiting to be removed. Links are never followed."""
    root = data_dir / ORIGINALS
    for folder, dirs, names in os.walk(root, followlinks=False):
        dirs.sort()
        for name in sorted(names):
            path = Path(folder) / name
            if name.startswith(".upload-") or path.is_symlink() or not path.is_file():
                continue
            stored = path.relative_to(data_dir).as_posix()
            if stored in wanted:
                yield f"data/{stored}", path


def _add(tar: tarfile.TarFile, name: str, path: Path) -> Entry:
    with path.open("rb") as handle:
        stat = os.fstat(handle.fileno())
        info = tarfile.TarInfo(name)
        info.size = stat.st_size
        info.mtime = int(stat.st_mtime)
        info.mode = 0o600
        source = _Hashing(handle)
        tar.addfile(info, cast(BinaryIO, source))
    return Entry(info.size, source.digest.hexdigest())


def write(
    out: BinaryIO,
    *,
    dump: Path,
    data_dir: Path,
    originals: Container[str],
    alembic_head: str,
    passphrase: bytes | None,
) -> Manifest:
    """Write a whole archive into ``out``, with the files in ``originals``."""
    encrypter = crypto.EncryptingWriter(out, passphrase) if passphrase is not None else None
    sink = cast(BinaryIO, encrypter) if encrypter is not None else out
    with tarfile.open(fileobj=sink, mode="w|", format=tarfile.PAX_FORMAT) as tar:
        manifest = Manifest(
            app_version=__version__,
            alembic_head=alembic_head,
            created_at=datetime.now(UTC).isoformat(timespec="seconds"),
            dump=_add(tar, DUMP, dump),
        )
        for name, path in original_files(data_dir, originals):
            manifest.files[name] = _add(tar, name, path)
        body = json.dumps(
            {
                "format_version": FORMAT_VERSION,
                "app_version": manifest.app_version,
                "alembic_head": manifest.alembic_head,
                "created_at": manifest.created_at,
                "database_dump": {
                    "name": DUMP,
                    "size": manifest.dump.size,
                    "sha256": manifest.dump.sha256,
                },
                "files": [
                    {"path": n, "size": e.size, "sha256": e.sha256}
                    for n, e in manifest.files.items()
                ],
            },
            indent=1,
        ).encode("utf-8")
        info = tarfile.TarInfo(MANIFEST)
        info.size = len(body)
        info.mode = 0o600
        tar.addfile(info, io.BytesIO(body))
    if encrypter is not None:
        encrypter.finish()
    return manifest


def _check_member(member: tarfile.TarInfo) -> str:
    name = member.name
    if not member.isreg() or member.sparse is not None:
        raise BackupError(f"Refusing the archive: {name!r} is not a regular file")
    parts = name.split("/")
    if (
        any(p in ("", ".", "..") for p in parts)
        or any(c in name for c in ("\\", ":", "\0"))
        or PurePosixPath(name).is_absolute()
    ):
        raise BackupError(f"Refusing the archive: unsafe path {name!r}")
    if name not in (MANIFEST, DUMP) and not name.startswith(DATA_PREFIX):
        raise BackupError(f"Refusing the archive: unexpected entry {name!r}")
    return name


def private_dirs(root: Path, parts: list[str]) -> None:
    """Create ``root/parts...``, each level readable by its owner only."""
    for part in parts:
        root = root / part
        root.mkdir(mode=0o700, exist_ok=True)


def _create_private(path: Path) -> BinaryIO:
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
    return os.fdopen(os.open(path, flags, 0o600), "wb")


def _consume(source: BinaryIO, target: Path | None) -> Entry:
    digest = hashlib.sha256()
    size = 0
    handle = None
    if target is not None:
        handle = _create_private(target)
    try:
        while block := source.read(_BLOCK):
            digest.update(block)
            size += len(block)
            if handle is not None:
                handle.write(block)
    finally:
        if handle is not None:
            handle.close()
    return Entry(size, digest.hexdigest())


def _parse_manifest(body: bytes) -> Manifest:
    try:
        raw: Any = json.loads(body.decode("utf-8"))
        if raw["format_version"] != FORMAT_VERSION:
            raise BackupError(f"Unsupported archive format version {raw['format_version']!r}")
        dump = raw["database_dump"]
        files = {str(f["path"]): Entry(int(f["size"]), str(f["sha256"])) for f in raw["files"]}
        if dump["name"] != DUMP or len(files) != len(raw["files"]):
            raise ValueError
        return Manifest(
            app_version=str(raw["app_version"]),
            alembic_head=str(raw["alembic_head"]),
            created_at=str(raw["created_at"]),
            dump=Entry(int(dump["size"]), str(dump["sha256"])),
            files=files,
        )
    except (ValueError, KeyError, TypeError) as exc:
        raise BackupError("The manifest is not valid") from exc


def _open(raw: BinaryIO, passphrase: Callable[[], bytes] | None) -> BinaryIO:
    encrypted = raw.read(len(crypto.MAGIC)) == crypto.MAGIC
    raw.seek(0)
    if encrypted:
        if passphrase is None:
            raise BackupError("The archive is encrypted: give --passphrase-file")
        return cast(BinaryIO, crypto.DecryptingReader(raw, passphrase()))
    if passphrase is not None:
        # Accepting it would let an unauthenticated file replace an encrypted backup.
        raise BackupError("A passphrase was given but the archive is not encrypted")
    return raw


def read(path: Path, *, passphrase: bytes | None, into: Path | None = None) -> Manifest:
    """Read a whole archive and check it against its manifest. With ``into``, its
    files are also written there (``db.dump`` and ``data/...``); what was written is
    only to be trusted when this returns."""
    seen: dict[str, Entry] = {}
    body: bytes | None = None
    try:
        with path.open("rb") as raw:
            stream = _open(raw, None if passphrase is None else lambda: passphrase)
            with tarfile.open(fileobj=stream, mode="r|") as tar:
                for member in tar:
                    name = _check_member(member)
                    if name in seen or (name == MANIFEST and body is not None):
                        raise BackupError(f"Refusing the archive: {name!r} appears twice")
                    source = tar.extractfile(member)
                    if source is None:  # pragma: no cover - regular files always have one
                        raise BackupError(f"Cannot read {name!r}")
                    if name == MANIFEST:
                        if member.size > _MANIFEST_LIMIT:
                            raise BackupError("The manifest is too large")
                        body = source.read()
                        continue
                    target = None
                    if into is not None:
                        parts = name.split("/")
                        private_dirs(into, parts[:-1])
                        target = into.joinpath(*parts)
                    seen[name] = _consume(cast(BinaryIO, source), target)
            # tarfile stops at its end marker: authenticate what follows too.
            while stream.read(_BLOCK):
                pass
    except tarfile.TarError as exc:
        raise BackupError("The archive is damaged or truncated") from exc
    except OSError as exc:
        raise BackupError(f"Cannot read or extract the archive: {exc.strerror or exc}") from exc
    if body is None:
        raise BackupError("The archive is damaged or truncated: no manifest")
    manifest = _parse_manifest(body)
    expected = {DUMP: manifest.dump, **manifest.files}
    missing = sorted(expected.keys() - seen.keys())
    extra = sorted(seen.keys() - expected.keys())
    wrong = sorted(n for n in expected.keys() & seen.keys() if expected[n] != seen[n])
    for label, names in (("missing", missing), ("not listed", extra), ("altered", wrong)):
        if names:
            raise BackupError(
                f"The archive does not match its manifest: {len(names)} file(s) {label}, "
                f"first {names[0]!r}"
            )
    return manifest
