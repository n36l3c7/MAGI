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

    # Model providers. Secrets: never logged, never returned by the API.
    anthropic_api_key: SecretStr | None = Field(default=None, validation_alias="ANTHROPIC_API_KEY")
    # May embed credentials (user:pass@host), so it is handled as a secret too.
    ollama_base_url: SecretStr | None = Field(default=None, validation_alias="OLLAMA_BASE_URL")

    # Chat turns.
    chat_max_tokens: int = Field(default=2048, ge=1, validation_alias="MAGI_CHAT_MAX_TOKENS")
    chat_history_token_budget: int = Field(
        default=8000, ge=1, validation_alias="MAGI_CHAT_HISTORY_TOKEN_BUDGET"
    )
    # A `streaming` answer not touched for this long is considered crashed.
    chat_stream_stale_seconds: int = Field(
        default=120, ge=10, validation_alias="MAGI_CHAT_STREAM_STALE_SECONDS"
    )
    # Concurrent streaming answers one user may have across all of their sessions.
    chat_max_streams_per_user: int = Field(
        default=3, ge=1, validation_alias="MAGI_CHAT_MAX_STREAMS_PER_USER"
    )
    # SSE keep-alive comment interval while waiting for the provider.
    chat_heartbeat_seconds: float = Field(
        default=15.0, gt=0, validation_alias="MAGI_CHAT_HEARTBEAT_SECONDS"
    )

    @field_validator("anthropic_api_key", "ollama_base_url", mode="before")
    @classmethod
    def _blank_is_unset(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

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
