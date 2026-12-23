"""Unit tests for security primitives, audit guard and permission catalogue (no database)."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from magi.casper import audit, auth_service, permissions, security
from magi.casper.deps import require
from magi.casper.models import LoginState
from magi.config import Settings, get_settings

T0 = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)


# --- passwords -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "password",
    ["", "short", "elevenchars", " " * 20, "x" * (security.PASSWORD_MAX_LENGTH + 1)],
)
def test_password_policy_rejects(password: str) -> None:
    with pytest.raises(security.PasswordPolicyError):
        security.check_password_policy(password)


def test_password_policy_rejects_username() -> None:
    with pytest.raises(security.PasswordPolicyError):
        security.check_password_policy("LongUsername12", username="longusername12")


def test_password_policy_accepts_twelve_chars() -> None:
    security.check_password_policy("twelve chars")


def test_hash_and_verify() -> None:
    h = security.hash_password("a strong passphrase")
    assert h.startswith("$argon2id$")
    assert "a strong passphrase" not in h
    assert security.verify_password(h, "a strong passphrase")
    assert not security.verify_password(h, "a strong passphrasE")
    assert not security.verify_password(None, "anything at all")
    assert not security.verify_password("not-a-hash", "anything at all")


def test_needs_rehash_when_parameters_change() -> None:
    from argon2 import PasswordHasher

    weaker = PasswordHasher(time_cost=1, memory_cost=512, parallelism=1).hash("pw pw pw pw pw")
    assert security.password_needs_rehash(weaker)
    assert not security.password_needs_rehash(security.hash_password("pw pw pw pw pw"))


def test_production_argon2_defaults() -> None:
    # Only the explicit test environment variables lower the cost.
    fields = Settings.model_fields
    assert fields["argon2_time_cost"].default == 3
    assert fields["argon2_memory_cost"].default == 65536
    assert fields["argon2_parallelism"].default == 4


# --- tokens --------------------------------------------------------------------------


def test_tokens_are_random_and_hashed() -> None:
    a, b = security.new_token(), security.new_token()
    assert a != b
    assert len(a) >= 43  # 32 bytes, url-safe base64
    h = security.hash_token(a)
    assert len(h) == 64 and a not in h
    assert security.hash_token(a) == h


# --- encryption ----------------------------------------------------------------------


def test_totp_secret_encryption_roundtrip(monkeypatch: pytest.MonkeyPatch) -> None:
    secret = security.new_totp_secret()
    token = security.encrypt_totp_secret(secret)
    assert secret not in token
    assert security.decrypt_totp_secret(token) == secret

    # A different MAGI_SECRET_KEY cannot decrypt it.
    from pydantic import SecretStr

    other = get_settings().model_copy(update={"secret_key": SecretStr("another-key")})
    monkeypatch.setattr(security, "get_settings", lambda: other)
    with pytest.raises(security.SecretDecryptionError):
        security.decrypt_totp_secret(token)


# --- TOTP ----------------------------------------------------------------------------


def _code(secret: str, at: datetime) -> str:
    return security.totp_code_at_step(secret, security.totp_step(at))


def test_totp_window_plus_minus_one_step() -> None:
    secret = security.new_totp_secret()
    step = security.totp_step(T0)
    for offset in (-1, 0, 1):
        code = security.totp_code_at_step(secret, step + offset)
        assert security.match_totp(secret, code, T0, None) == step + offset
    for offset in (-3, -2, 2, 3):
        code = security.totp_code_at_step(secret, step + offset)
        if all(code != security.totp_code_at_step(secret, step + o) for o in (-1, 0, 1)):
            assert security.match_totp(secret, code, T0, None) is None


def test_totp_replay_rejected() -> None:
    secret = security.new_totp_secret()
    code = _code(secret, T0)
    step = security.match_totp(secret, code, T0, None)
    assert step is not None
    assert security.match_totp(secret, code, T0, step) is None
    assert security.match_totp(secret, code, T0 + timedelta(seconds=20), step) is None
    # An older code from within the window is also rejected after a newer one was used.
    older = security.totp_code_at_step(secret, step - 1)
    assert security.match_totp(secret, older, T0, step) is None


@pytest.mark.parametrize("bad", ["", "12345", "1234567", "abcdef", "12 34 5"])
def test_totp_malformed(bad: str) -> None:
    assert security.match_totp(security.new_totp_secret(), bad, T0, None) is None


def test_provisioning_uri() -> None:
    uri = security.totp_provisioning_uri(security.new_totp_secret(), "alice")
    assert uri.startswith("otpauth://totp/") and "issuer=MAGI" in uri


# --- recovery codes ------------------------------------------------------------------


def test_recovery_codes() -> None:
    codes = security.new_recovery_codes()
    assert len(codes.codes) == 10 == len(set(codes.codes))
    for code, h in zip(codes.codes, codes.hashes, strict=True):
        assert code not in h
        assert security.hash_recovery_code(code.upper().replace("-", " ")) == h


# --- audit guard ---------------------------------------------------------------------


class _FakeSession:
    def __init__(self) -> None:
        self.added: list[Any] = []
        self.info: dict[str, Any] = {}

    def add(self, obj: Any) -> None:
        self.added.append(obj)


@pytest.mark.parametrize(
    "details",
    [
        {"password": "x"},
        {"new_password": "x"},
        {"token": "x"},
        {"totp_secret": "x"},
        {"code": "123456"},
        {"recovery_codes": ["a"]},
        {"nested": {"api_key": "x"}},
        {"items": [{"secret": "x"}]},
    ],
)
def test_audit_rejects_secret_keys(details: dict[str, Any]) -> None:
    with pytest.raises(audit.AuditDetailsError):
        audit.record(_FakeSession(), None, "x", "user", None, details)  # type: ignore[arg-type]


def test_audit_record_fields() -> None:
    session = _FakeSession()
    actor = SimpleNamespace(id="00000000-0000-0000-0000-000000000001", username="alice")
    event = audit.record(
        session,  # type: ignore[arg-type]
        actor,  # type: ignore[arg-type]
        audit.AuditAction.ROLE_ASSIGNED,
        audit.AuditTarget.USER,
        "abc",
        {"role": "editor"},
        at=T0,
    )
    assert session.added == [event]
    assert event.action == "role.assigned" and event.actor_username == "alice"
    assert event.target_type == "user" and event.target_id == "abc" and event.at == T0


# --- permissions and state -----------------------------------------------------------


def test_permission_catalogue() -> None:
    assert permissions.ALL_PERMISSIONS == {
        "sessions.use",
        "sessions.autonomy",
        "sessions.tools.approve",
        "sessions.collaborate",
        "documents.read_shared",
        "documents.write_own",
        "documents.edit_shared",
        "documents.share_own",
        "entities.edit",
        "collections.manage",
        "providers.manage",
        "users.manage",
        "users.delete",
        "roles.manage",
        "audit.read",
        "settings.manage",
        "feedback.read",
        "evaluation.read",
        "evaluation.manage",
        "usage.read",
        "api_keys.use",
        "comments.write",
        "comments.moderate",
        "documents.review",
        "templates.manage",
        "integrations.manage",
        "integrations.nik.use",
        "integrations.nik.write",
        "integrations.nik.sessions",
        "integrations.nik.sessions.follow",
    }
    assert permissions.effective(["sessions.use", "bogus"]) == {"sessions.use"}
    assert permissions.unknown_permissions(["bogus", "audit.read"]) == {"bogus"}


def test_require_rejects_unknown_permission() -> None:
    with pytest.raises(ValueError, match="Unknown permission"):
        require("admin")


@pytest.mark.parametrize(
    ("must_change", "mfa_enabled", "mfa_required", "expected", "reason"),
    [
        (False, False, False, LoginState.FULL, None),
        (True, False, False, LoginState.RESTRICTED, "password_change_required"),
        (False, False, True, LoginState.RESTRICTED, "mfa_enrollment_required"),
        (False, True, True, LoginState.FULL, None),
        (True, True, True, LoginState.RESTRICTED, "password_change_required"),
    ],
)
def test_compute_state(
    must_change: bool,
    mfa_enabled: bool,
    mfa_required: bool,
    expected: LoginState,
    reason: str | None,
) -> None:
    user: Any = SimpleNamespace(must_change_password=must_change, mfa_enabled=mfa_enabled)
    assert auth_service.compute_state(user, mfa_required) is expected
    assert auth_service.restriction_reason(user, mfa_required) == reason
