import pytest

from magi.config import Settings


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("postgresql://u:p@h:5432/d", "postgresql+asyncpg://u:p@h:5432/d"),
        ("postgres://u:p@h:5432/d", "postgresql+asyncpg://u:p@h:5432/d"),
        ("postgresql+asyncpg://u:p@h:5432/d", "postgresql+asyncpg://u:p@h:5432/d"),
    ],
)
def test_async_database_url(raw: str, expected: str) -> None:
    settings = Settings(database_url=raw, MAGI_SECRET_KEY="x")  # type: ignore[call-arg]
    assert settings.async_database_url == expected


def test_secret_key_is_masked() -> None:
    settings = Settings(database_url="postgresql://u:p@h/d", MAGI_SECRET_KEY="hunter2")  # type: ignore[call-arg]
    assert "hunter2" not in repr(settings)
    assert settings.secret_key.get_secret_value() == "hunter2"
