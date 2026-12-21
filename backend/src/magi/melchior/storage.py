"""Content-addressed storage for original files.

A file lives at ``<data_dir>/originals/<aa>/<bb>/<sha256>``. The path is derived only
from the SHA-256 of the bytes, never from anything the client sent.
"""

import hashlib
import os
import re
import tempfile
from pathlib import Path

from magi.config import get_settings

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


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
