"""Chunked authenticated encryption of an archive stream.

Layout: a clear header (magic, format version, scrypt parameters, chunk size, salt)
followed by AES-256-GCM chunks of ``chunk size`` plaintext bytes plus a 16-byte tag.
The last chunk may be shorter. The nonce is the chunk counter followed by a final-chunk
flag, so reordered, dropped or truncated chunks do not authenticate; the header is the
additional authenticated data of every chunk. The key is derived with scrypt from the
passphrase and a random salt, hence unique for each file.
"""

import io
import os
import stat
import struct
import sys
from pathlib import Path
from typing import BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from magi.backup.errors import BackupError

MAGIC = b"MAGIBKUP"
VERSION = 1
# magic, version, log2(n), r, p, chunk size, salt
_HEADER = struct.Struct(">8sBBBBI16s")
_TAG = 16

SCRYPT_LOG2_N = 17
SCRYPT_R = 8
SCRYPT_P = 1
CHUNK_SIZE = 1024 * 1024
# Bounds on what a header may ask for: a forged file must not exhaust the machine.
_LOG2_N = range(10, 21)
_R = range(1, 17)
_P = range(1, 5)
# Memory of one derivation (128 * n * r bytes).
_MAX_SCRYPT_MEMORY = 256 * 1024 * 1024
MIN_PASSPHRASE = 12
_CHUNK = range(64, 16 * 1024 * 1024 + 1)

WRONG_OR_DAMAGED = "Cannot decrypt: wrong passphrase, or the archive is damaged or truncated"


def read_passphrase(path: Path) -> bytes:
    """The passphrase in a file, without its trailing line break."""
    try:
        value = path.read_bytes().rstrip(b"\r\n")
        mode = path.stat().st_mode
    except OSError as exc:
        raise BackupError(f"Cannot read the passphrase file: {exc.strerror}") from exc
    if len(value.decode("utf-8", errors="replace")) < MIN_PASSPHRASE:
        raise BackupError(f"The passphrase must be at least {MIN_PASSPHRASE} characters")
    if os.name == "posix" and mode & (stat.S_IRWXG | stat.S_IRWXO):
        print(
            f"warning: {path} is accessible to group or others (chmod 400 it)",
            file=sys.stderr,
        )
    return value


def _key(passphrase: bytes, salt: bytes, log2_n: int, r: int, p: int) -> AESGCM:
    return AESGCM(Scrypt(salt=salt, length=32, n=1 << log2_n, r=r, p=p).derive(passphrase))


def _nonce(counter: int, final: bool) -> bytes:
    return counter.to_bytes(11, "big") + (b"\x01" if final else b"\x00")


class EncryptingWriter(io.RawIOBase):
    """Encrypts what is written into ``raw``. ``finish`` writes the final chunk."""

    def __init__(self, raw: BinaryIO, passphrase: bytes) -> None:
        super().__init__()
        salt = os.urandom(16)
        self._raw = raw
        self._chunk = CHUNK_SIZE
        self._header = _HEADER.pack(
            MAGIC, VERSION, SCRYPT_LOG2_N, SCRYPT_R, SCRYPT_P, self._chunk, salt
        )
        self._aead = _key(passphrase, salt, SCRYPT_LOG2_N, SCRYPT_R, SCRYPT_P)
        self._buffer = bytearray()
        self._counter = 0
        raw.write(self._header)

    def writable(self) -> bool:
        return True

    def _emit(self, plain: bytes, final: bool) -> None:
        nonce = _nonce(self._counter, final)
        self._raw.write(self._aead.encrypt(nonce, plain, self._header))
        self._counter += 1

    def write(self, data) -> int:  # type: ignore[no-untyped-def]
        self._buffer += data
        # Keep at least one byte back: the last chunk is flagged, and only the end knows.
        while len(self._buffer) > self._chunk:
            self._emit(bytes(self._buffer[: self._chunk]), final=False)
            del self._buffer[: self._chunk]
        return len(data)

    def finish(self) -> None:
        self._emit(bytes(self._buffer), final=True)
        self._buffer.clear()


class DecryptingReader(io.RawIOBase):
    """Plaintext of an encrypted stream whose magic has not been consumed yet."""

    def __init__(self, raw: BinaryIO, passphrase: bytes) -> None:
        super().__init__()
        header = raw.read(_HEADER.size)
        if len(header) != _HEADER.size:
            raise BackupError("The archive header is truncated")
        magic, version, log2_n, r, p, chunk, salt = _HEADER.unpack(header)
        if magic != MAGIC:
            raise BackupError("Not an encrypted MAGI backup")
        if version != VERSION:
            raise BackupError(f"Unsupported encryption format version {version}")
        if (
            log2_n not in _LOG2_N
            or r not in _R
            or p not in _P
            or chunk not in _CHUNK
            or 128 * (1 << log2_n) * r > _MAX_SCRYPT_MEMORY
        ):
            raise BackupError("The archive header holds invalid parameters")
        self._raw = raw
        self._header = header
        self._size = chunk + _TAG
        self._aead = _key(passphrase, salt, log2_n, r, p)
        self._counter = 0
        self._next = raw.read(self._size)
        self._plain = b""
        self._done = False
        # Authenticate the first chunk now: a wrong passphrase is reported as such.
        self._advance()

    def readable(self) -> bool:
        return True

    def _advance(self) -> None:
        block = self._next
        self._next = self._raw.read(self._size) if len(block) == self._size else b""
        final = not self._next
        try:
            self._plain = self._aead.decrypt(_nonce(self._counter, final), block, self._header)
        except (InvalidTag, ValueError) as exc:
            raise BackupError(WRONG_OR_DAMAGED) from exc
        self._counter += 1
        self._done = final

    def read(self, size: int = -1) -> bytes:
        parts: list[bytes] = []
        wanted = size
        while wanted != 0:
            if not self._plain:
                if self._done:
                    break
                self._advance()
                continue
            take = self._plain if wanted < 0 else self._plain[:wanted]
            self._plain = self._plain[len(take) :]
            parts.append(take)
            if wanted > 0:
                wanted -= len(take)
        return b"".join(parts)
