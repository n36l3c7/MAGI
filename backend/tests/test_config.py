from typing import Any

import pytest
from pydantic import ValidationError

from magi.config import Settings

GOOD_KEY = "k" * 48


def make(**values: Any) -> Settings:
    values.setdefault("database_url", "postgresql://u:p@h/d")
    values.setdefault("MAGI_SECRET_KEY", GOOD_KEY)
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("postgresql://u:p@h:5432/d", "postgresql+asyncpg://u:p@h:5432/d"),
        ("postgres://u:p@h:5432/d", "postgresql+asyncpg://u:p@h:5432/d"),
        ("postgresql+asyncpg://u:p@h:5432/d", "postgresql+asyncpg://u:p@h:5432/d"),
    ],
)
def test_async_database_url(raw: str, expected: str) -> None:
    assert make(database_url=raw).async_database_url == expected


def test_secret_key_is_masked() -> None:
    settings = make(MAGI_SECRET_KEY="hunter2" * 6)
    assert "hunter2" not in repr(settings)
    assert settings.secret_key.get_secret_value() == "hunter2" * 6


@pytest.mark.parametrize("key", ["CHANGE_ME", "change_me", " CHANGE_ME ", "", "x" * 31])
def test_secret_key_rejected(key: str) -> None:
    with pytest.raises(ValidationError, match="MAGI_SECRET_KEY") as info:
        make(MAGI_SECRET_KEY=key)
    assert "secrets.token_urlsafe" in str(info.value)


def test_secret_key_minimum_length_accepted() -> None:
    assert make(MAGI_SECRET_KEY="x" * 32).secret_key.get_secret_value() == "x" * 32


def test_secret_key_is_mandatory(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MAGI_SECRET_KEY", raising=False)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, database_url="postgresql://u:p@h/d")  # type: ignore[call-arg]


def test_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MAGI_ENVIRONMENT", raising=False)
    assert make().environment == "production"
    assert not make().is_development
    monkeypatch.setenv("MAGI_ENVIRONMENT", "development")
    assert make().is_development


def test_get_settings_error_never_echoes_the_value(monkeypatch: pytest.MonkeyPatch) -> None:
    from magi.config import ConfigurationError, get_settings

    monkeypatch.setenv("MAGI_SECRET_KEY", "my-short-secret")
    get_settings.cache_clear()
    try:
        with pytest.raises(ConfigurationError) as info:
            get_settings()
        message = str(info.value)
        assert "MAGI_SECRET_KEY" in message and "my-short-secret" not in message
        assert info.value.__cause__ is None and info.value.__suppress_context__
    finally:
        get_settings.cache_clear()
