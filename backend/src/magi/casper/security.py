"""Security primitives: password hashing, login tokens, TOTP, secret encryption.

Nothing in this module logs or returns secrets other than to its direct caller.
"""

import base64
import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache

import anyio.to_thread
import pyotp
from anyio import CapacityLimiter
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from pydantic import SecretStr

from magi.config import get_settings

PASSWORD_MIN_LENGTH = 12
PASSWORD_MAX_LENGTH = 1024

TOKEN_BYTES = 32

TOTP_INTERVAL = 30
TOTP_DIGITS = 6
TOTP_VALID_WINDOW = 1  # steps accepted on each side of the current one
TOTP_ISSUER = "MAGI"

RECOVERY_CODE_COUNT = 10
_RECOVERY_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # no 0/o, 1/i/l
_RECOVERY_GROUPS = 3
_RECOVERY_GROUP_LEN = 4

# No look-alike characters: a temporary password is read out or typed by a person.
_TEMPORARY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"
_TEMPORARY_LENGTH = 22

_HKDF_INFO_TOTP = b"magi/totp-secret-encryption/v1"


# --- passwords -----------------------------------------------------------------------


class PasswordPolicyError(ValueError):
    """The password does not satisfy the policy. The message is safe to show."""


def new_temporary_password() -> str:
    """For somebody else to hand over: it must be changed at the first login."""
    return "".join(secrets.choice(_TEMPORARY_ALPHABET) for _ in range(_TEMPORARY_LENGTH))


def check_password_policy(password: str, *, username: str | None = None) -> None:
    if len(password) < PASSWORD_MIN_LENGTH:
        raise PasswordPolicyError(
            f"Password must be at least {PASSWORD_MIN_LENGTH} characters long"
        )
    if len(password) > PASSWORD_MAX_LENGTH:
        raise PasswordPolicyError(f"Password must be at most {PASSWORD_MAX_LENGTH} characters")
    if not password.strip():
        raise PasswordPolicyError("Password must not be blank")
    if username and password.strip().casefold() == username.strip().casefold():
        raise PasswordPolicyError("Password must not be the username")


@lru_cache
def _hasher() -> PasswordHasher:
    s = get_settings()
    return PasswordHasher(
        time_cost=s.argon2_time_cost,
        memory_cost=s.argon2_memory_cost,
        parallelism=s.argon2_parallelism,
    )


def reset_hasher_cache() -> None:
    """Forget the cached hasher and dummy hash (after a settings change)."""
    global _argon2_limiter
    _hasher.cache_clear()
    _dummy_hash.cache_clear()
    _argon2_limiter = None


def hash_password(password: str) -> str:
    return _hasher().hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    """Verify a password. With no stored hash, burns comparable time and fails."""
    if password_hash is None:
        burn_password_check(password)
        return False
    try:
        return _hasher().verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def password_needs_rehash(password_hash: str) -> bool:
    try:
        return _hasher().check_needs_rehash(password_hash)
    except InvalidHashError:
        return True


@lru_cache
def _dummy_hash() -> str:
    return _hasher().hash(secrets.token_urlsafe(16))


def burn_password_check(password: str) -> None:
    """Spend the time of a real verification, for unknown users."""
    try:
        _hasher().verify(_dummy_hash(), password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        pass


# Argon2 is CPU- and memory-heavy: run it in worker threads so the event loop keeps
# serving requests, and cap concurrency so a login burst cannot exhaust memory.
_argon2_limiter: CapacityLimiter | None = None


def _limiter() -> CapacityLimiter:
    global _argon2_limiter
    if _argon2_limiter is None:
        _argon2_limiter = CapacityLimiter(get_settings().argon2_max_threads)
    return _argon2_limiter


async def hash_password_async(password: str) -> str:
    return await anyio.to_thread.run_sync(hash_password, password, limiter=_limiter())


async def verify_password_async(password_hash: str | None, password: str) -> bool:
    return await anyio.to_thread.run_sync(
        verify_password, password_hash, password, limiter=_limiter()
    )


async def burn_password_check_async(password: str) -> None:
    await anyio.to_thread.run_sync(burn_password_check, password, limiter=_limiter())


# --- login tokens --------------------------------------------------------------------


def new_token() -> str:
    """Opaque random login token. Returned once, never stored."""
    return secrets.token_urlsafe(TOKEN_BYTES)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


# --- secret encryption ---------------------------------------------------------------


def _derive_key(master: SecretStr, info: bytes) -> bytes:
    hkdf = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info)
    return base64.urlsafe_b64encode(hkdf.derive(master.get_secret_value().encode("utf-8")))


def _keyed(info: bytes) -> MultiFernet:
    """Writes with ``MAGI_SECRET_KEY``; reads with it, then with
    ``MAGI_SECRET_KEY_PREVIOUS`` when that is set (key rotation)."""
    settings = get_settings()
    masters = [settings.secret_key]
    if settings.secret_key_previous is not None:
        masters.append(settings.secret_key_previous)
    return MultiFernet([Fernet(_derive_key(m, info)) for m in masters])


def fernet_for(info: bytes) -> MultiFernet:
    """Encryption keyed from ``MAGI_SECRET_KEY`` with a purpose-specific HKDF label.
    What it encrypts and is stored must be re-encrypted by ``casper.key_rotation``."""
    if info == _HKDF_INFO_TOTP:
        raise ValueError("The TOTP label is reserved")
    return _keyed(info)


def _totp_fernet() -> MultiFernet:
    return _keyed(_HKDF_INFO_TOTP)


def encrypt_totp_secret(secret: str) -> str:
    return _totp_fernet().encrypt(secret.encode("ascii")).decode("ascii")


class SecretDecryptionError(Exception):
    """A stored secret cannot be decrypted (wrong or rotated MAGI_SECRET_KEY)."""


def decrypt_totp_secret(token: str) -> str:
    try:
        return _totp_fernet().decrypt(token.encode("ascii")).decode("ascii")
    except InvalidToken as exc:
        raise SecretDecryptionError("Stored TOTP secret cannot be decrypted") from exc


def rotate_totp_secret(token: str) -> str:
    """The same secret encrypted with the current ``MAGI_SECRET_KEY``."""
    return encrypt_totp_secret(decrypt_totp_secret(token))


# --- TOTP ----------------------------------------------------------------------------


def new_totp_secret() -> str:
    return pyotp.random_base32()


def totp_provisioning_uri(secret: str, username: str) -> str:
    return pyotp.TOTP(secret, digits=TOTP_DIGITS, interval=TOTP_INTERVAL).provisioning_uri(
        name=username, issuer_name=TOTP_ISSUER
    )


def totp_step(at: datetime) -> int:
    return int(at.timestamp()) // TOTP_INTERVAL


def totp_code_at_step(secret: str, step: int) -> str:
    return pyotp.TOTP(secret, digits=TOTP_DIGITS, interval=TOTP_INTERVAL).generate_otp(step)


def match_totp(secret: str, code: str, at: datetime, last_step: int | None) -> int | None:
    """Return the matched time step, or None.

    Accepts the current step and one on each side. A step at or before
    ``last_step`` is rejected, so an accepted code cannot be replayed.
    """
    code = code.strip().replace(" ", "")
    if len(code) != TOTP_DIGITS or not (code.isascii() and code.isdigit()):
        return None
    current = totp_step(at)
    matched: int | None = None
    for step in range(current - TOTP_VALID_WINDOW, current + TOTP_VALID_WINDOW + 1):
        if hmac.compare_digest(totp_code_at_step(secret, step), code) and matched is None:
            matched = step
    if matched is None or (last_step is not None and matched <= last_step):
        return None
    return matched


# --- recovery codes ------------------------------------------------------------------


@dataclass(frozen=True)
class RecoveryCodeSet:
    codes: list[str]
    hashes: list[str]


def normalize_recovery_code(code: str) -> str:
    return "".join(ch for ch in code.lower() if ch.isalnum())


def hash_recovery_code(code: str) -> str:
    return hashlib.sha256(normalize_recovery_code(code).encode("utf-8")).hexdigest()


def new_recovery_codes(count: int = RECOVERY_CODE_COUNT) -> RecoveryCodeSet:
    codes = [
        "-".join(
            "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(_RECOVERY_GROUP_LEN))
            for _ in range(_RECOVERY_GROUPS)
        )
        for _ in range(count)
    ]
    return RecoveryCodeSet(codes=codes, hashes=[hash_recovery_code(c) for c in codes])
