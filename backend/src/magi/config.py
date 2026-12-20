"""Application settings read from environment variables."""

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_ROOT_ENV = Path(__file__).resolve().parents[3] / ".env"

SECRET_KEY_MIN_LENGTH = 32
_SECRET_KEY_PLACEHOLDERS = frozenset({"change_me", "changeme"})
_SECRET_KEY_HINT = 'generate one with: python -c "import secrets; print(secrets.token_urlsafe(48))"'  # noqa: S105


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=_ROOT_ENV, extra="ignore")

    database_url: str
    secret_key: SecretStr = Field(validation_alias="MAGI_SECRET_KEY")
    # "production" (default) or "development" (local plain-HTTP work only).
    environment: str = Field(default="production", validation_alias="MAGI_ENVIRONMENT")

    # Argon2id cost parameters. Defaults follow argon2-cffi's recommended profile;
    # lower them only for tests.
    argon2_time_cost: int = Field(default=3, ge=1, validation_alias="MAGI_ARGON2_TIME_COST")
    argon2_memory_cost: int = Field(default=65536, ge=8, validation_alias="MAGI_ARGON2_MEMORY_COST")
    argon2_parallelism: int = Field(default=4, ge=1, validation_alias="MAGI_ARGON2_PARALLELISM")
    # Maximum concurrent Argon2 computations, run in worker threads off the event loop.
    argon2_max_threads: int = Field(default=4, ge=1, validation_alias="MAGI_ARGON2_MAX_THREADS")

    @field_validator("secret_key")
    @classmethod
    def _check_secret_key(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value().strip()
        if raw.lower() in _SECRET_KEY_PLACEHOLDERS:
            raise ValueError(f"MAGI_SECRET_KEY is still the placeholder; {_SECRET_KEY_HINT}")
        if len(raw) < SECRET_KEY_MIN_LENGTH:
            raise ValueError(
                f"MAGI_SECRET_KEY must be at least {SECRET_KEY_MIN_LENGTH} characters; "
                + _SECRET_KEY_HINT
            )
        return value

    @property
    def is_development(self) -> bool:
        return self.environment == "development"

    @property
    def async_database_url(self) -> str:
        """Database URL normalized to the asyncpg driver."""
        url = self.database_url
        for prefix in ("postgresql://", "postgres://"):
            if url.startswith(prefix):
                return "postgresql+asyncpg://" + url[len(prefix) :]
        return url


class ConfigurationError(RuntimeError):
    """Settings are missing or invalid. The message never contains the values."""


@lru_cache
def get_settings() -> Settings:
    try:
        return Settings()  # type: ignore[call-arg]
    except ValidationError as exc:
        # Pydantic's own message echoes the input, which may be a secret.
        problems = [
            f"{'.'.join(str(p) for p in err['loc']) or 'settings'}: {err['msg']}"
            for err in exc.errors()
        ]
        raise ConfigurationError("Invalid configuration:\n  " + "\n  ".join(problems)) from None
