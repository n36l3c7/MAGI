"""Changing ``MAGI_SECRET_KEY``. Negative cases: one secret that cannot be read changes
nothing at all, nothing readable is printed, stored or audited, and a column that holds a
ciphertext cannot be forgotten by the rotation."""

import logging
from collections.abc import Iterator
from typing import Any

import pytest
from httpx import AsyncClient
from pydantic import SecretStr, ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi import cli, db
from magi.balthasar.provider_config import decrypt_api_key, encrypt_api_key
from magi.casper import key_rotation, security
from magi.casper.clock import FakeClock
from magi.config import Settings, get_settings
from tests.conftest import DEFAULT_PASSWORD, MakeUser
from tests.helpers import audit_events
from tests.test_auth_mfa import code_for

pytestmark = pytest.mark.integration

OLD = "test-secret-key-not-for-production-0123456789"
NEW = "another-secret-key-not-for-production-98765"
API_KEY = "sk-KEYCANARY"


@pytest.fixture(autouse=True)
def _restore() -> Iterator[None]:
    settings = get_settings()
    before = (settings.secret_key, settings.secret_key_previous)
    yield
    settings.secret_key, settings.secret_key_previous = before


def keys(current: str, previous: str | None) -> None:
    settings = get_settings()
    settings.secret_key = SecretStr(current)
    settings.secret_key_previous = None if previous is None else SecretStr(previous)


async def stored(session: AsyncSession) -> tuple[str, str]:
    provider = (
        await session.execute(text("SELECT api_key_encrypted FROM providers WHERE id = 'claude'"))
    ).scalar_one()
    totp = (
        await session.execute(
            text("SELECT totp_secret_encrypted FROM users WHERE totp_secret_encrypted IS NOT NULL")
        )
    ).scalar_one()
    await session.commit()
    return provider, totp


@pytest.fixture
async def secret(db_session: AsyncSession, make_user: MakeUser) -> str:
    keys(OLD, None)
    user = await make_user("ann", mfa=True)
    await db_session.execute(
        text("UPDATE providers SET api_key_encrypted = :k WHERE id = 'claude'"),
        {"k": encrypt_api_key("claude", API_KEY)},
    )
    await db_session.commit()
    assert user.totp_secret_encrypted is not None
    return security.decrypt_totp_secret(user.totp_secret_encrypted)


async def test_rotation_end_to_end(
    db_session: AsyncSession, secret: str, api_client: AsyncClient, clock: FakeClock
) -> None:
    keys(NEW, OLD)
    # Before the command: what the old key wrote is still read, also to sign in.
    provider, totp = await stored(db_session)
    assert decrypt_api_key("claude", provider) == API_KEY
    assert security.decrypt_totp_secret(totp) == secret

    done = await cli.rotate_secret_key(db_session)
    assert (done.providers, done.authenticators) == (1, 1)
    # After it the old key is not needed any more.
    keys(NEW, None)
    provider, totp = await stored(db_session)
    assert decrypt_api_key("claude", provider) == API_KEY
    assert security.decrypt_totp_secret(totp) == secret
    r = await api_client.post(
        "/api/v1/auth/login", json={"username": "ann", "password": DEFAULT_PASSWORD}
    )
    assert r.json()["state"] == "mfa_pending"
    r = await api_client.post(
        "/api/v1/auth/mfa/verify",
        json={"code": code_for(secret, clock)},
        headers={"Authorization": f"Bearer {r.json()['token']}"},
    )
    assert r.status_code == 200, r.text
    keys(OLD, None)
    with pytest.raises(security.SecretDecryptionError):
        security.decrypt_totp_secret(totp)

    (event,) = await audit_events(db_session, "settings.encryption_key_rotated")
    assert event.actor_username == "cli"
    assert event.details == {"providers": 1, "authenticators": 1, "integrations": 0}


async def test_an_unreadable_secret_changes_nothing(
    db_session: AsyncSession, secret: str, caplog: pytest.LogCaptureFixture
) -> None:
    keys("a-third-secret-key-not-for-production-55555", None)
    await db_session.execute(
        text("UPDATE users SET totp_secret_encrypted = :k WHERE username = 'ann'"),
        {"k": security.encrypt_totp_secret(secret)},
    )
    await db_session.commit()
    before = await stored(db_session)
    keys(NEW, OLD)
    with caplog.at_level(logging.DEBUG), pytest.raises(cli.CliError) as failed:
        await cli.rotate_secret_key(db_session)
    assert await stored(db_session) == before
    assert await audit_events(db_session, "settings.encryption_key_rotated") == []
    said = str(failed.value) + caplog.text
    for hidden in (API_KEY, secret, OLD, NEW, *before):
        assert hidden not in said


async def test_rotation_needs_the_previous_key(db_session: AsyncSession, secret: str) -> None:
    keys(NEW, None)
    before = await stored(db_session)
    with pytest.raises(cli.CliError, match="MAGI_SECRET_KEY_PREVIOUS"):
        await cli.rotate_secret_key(db_session)
    assert await stored(db_session) == before


def test_the_previous_key_is_checked_like_the_current_one(monkeypatch: pytest.MonkeyPatch) -> None:
    def load(value: str) -> Any:
        monkeypatch.setenv("MAGI_SECRET_KEY_PREVIOUS", value)
        return Settings()  # type: ignore[call-arg]

    assert load("").secret_key_previous is None
    assert load(OLD).secret_key_previous.get_secret_value() == OLD
    assert OLD not in repr(load(OLD))
    with pytest.raises(ValidationError):
        load("short")


def test_every_encrypted_column_is_rotated() -> None:
    found = {
        f"{table.name}.{column.name}"
        for table in db.Base.metadata.sorted_tables
        for column in table.columns
        if column.name.endswith("_encrypted")
    }
    assert found == (key_rotation.ENCRYPTED_COLUMNS)
