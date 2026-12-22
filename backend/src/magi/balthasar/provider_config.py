"""Provider configuration: API key encryption and resolution of database plus environment.

Resolution order for both the API key and the base URL: the database value wins over
the environment variable. Nothing here logs or returns a key except to its caller,
and ``ResolvedProvider`` keeps secrets out of its ``repr``.
"""

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from cryptography.fernet import InvalidToken, MultiFernet
from pydantic import SecretStr

from magi.balthasar import provider_settings
from magi.balthasar.models import ProviderRow
from magi.casper import security
from magi.casper.security import SecretDecryptionError
from magi.config import Settings, get_settings

KeySource = Literal["database", "environment"]

_HKDF_INFO_PREFIX = b"magi/provider-api-key/v1/"

# Environment fallbacks, by provider id.
ENV_API_KEYS: dict[str, Callable[[Settings], SecretStr | None]] = {
    "claude": lambda s: s.anthropic_api_key,
    "openai": lambda s: s.openai_api_key,
}
ENV_BASE_URLS: dict[str, Callable[[Settings], SecretStr | None]] = {
    "local": lambda s: s.ollama_base_url,
}


def _fernet(provider_id: str) -> MultiFernet:
    return security.fernet_for(_HKDF_INFO_PREFIX + provider_id.encode("utf-8"))


def encrypt_api_key(provider_id: str, api_key: str) -> str:
    """Ciphertext for ``providers.api_key_encrypted``. The key is bound to the provider."""
    return _fernet(provider_id).encrypt(api_key.encode("utf-8")).decode("ascii")


def decrypt_api_key(provider_id: str, token: str) -> str:
    try:
        plain = _fernet(provider_id).decrypt(token.encode("ascii"))
    except InvalidToken as exc:
        raise SecretDecryptionError("Stored provider key cannot be decrypted") from exc
    return plain.decode("utf-8")


@dataclass(frozen=True)
class ResolvedProvider:
    """A provider row merged with the environment. Secrets are hidden from ``repr``."""

    id: str
    kind: str
    display_name: str
    enabled: bool
    settings: Mapping[str, Any]
    updated_at: datetime | None
    key_source: KeySource | None
    # True when a database key exists but cannot be decrypted (rotated MAGI_SECRET_KEY).
    key_unreadable: bool = False
    base_url_source: KeySource | None = None
    api_key: SecretStr | None = field(default=None, repr=False)
    base_url: SecretStr | None = field(default=None, repr=False)
    # Gemini: the Google Cloud project and location (settings, else environment).
    project: str | None = None
    location: str | None = None
    # Where the provider runs, for the TLP policy (``local``, ``trusted``, ``external``).
    locality: str = "external"
    # Last recorded health check (never a provider call at read time).
    health_status: str | None = None
    health_detail: str = ""
    health_checked_at: datetime | None = None

    @property
    def has_key(self) -> bool:
        return self.api_key is not None

    @property
    def has_base_url(self) -> bool:
        return self.base_url is not None

    @property
    def use_adc(self) -> bool:
        """Gemini only: use Application Default Credentials when no key is stored."""
        return self.settings.get("use_adc") is True

    @property
    def strip_reasoning(self) -> bool:
        return provider_settings.strip_reasoning_enabled(self.settings)

    def fingerprint(self) -> str:
        """Changes whenever anything an adapter is built from changes."""
        material = json.dumps(
            [
                self.kind,
                self.api_key.get_secret_value() if self.api_key else None,
                self.base_url.get_secret_value() if self.base_url else None,
                self.project,
                self.location,
                dict(self.settings),
            ],
            sort_keys=True,
            default=str,
        )
        return hashlib.sha256(material.encode("utf-8")).hexdigest()


def resolve(row: ProviderRow, settings: Settings | None = None) -> ResolvedProvider:
    settings = settings or get_settings()
    api_key: SecretStr | None = None
    key_source: KeySource | None = None
    key_unreadable = False
    if row.api_key_encrypted:
        key_source = "database"
        try:
            api_key = SecretStr(decrypt_api_key(row.id, row.api_key_encrypted))
        except SecretDecryptionError:
            key_unreadable = True
    elif not row.base_url:
        # A key from the environment is never combined with a base URL stored in the
        # database: it could be sent to a host chosen through the API.
        env_key = ENV_API_KEYS.get(row.id, lambda _s: None)(settings)
        if env_key is not None:
            api_key, key_source = env_key, "environment"

    base_url: SecretStr | None = None
    base_url_source: KeySource | None = None
    if row.base_url:
        base_url, base_url_source = SecretStr(row.base_url), "database"
    else:
        env_url = ENV_BASE_URLS.get(row.id, lambda _s: None)(settings)
        if env_url is not None:
            base_url, base_url_source = env_url, "environment"

    project: str | None = None
    location: str | None = None
    if row.kind == "gemini":
        stored = row.settings or {}
        project = _first_valid(
            provider_settings.is_valid_project, stored.get("project"), settings.google_cloud_project
        )
        location = _first_valid(
            provider_settings.is_valid_location,
            stored.get("location"),
            settings.google_cloud_location,
        )

    return ResolvedProvider(
        id=row.id,
        kind=row.kind,
        display_name=row.display_name,
        enabled=row.enabled,
        settings=dict(row.settings or {}),
        updated_at=row.updated_at,
        key_source=key_source,
        key_unreadable=key_unreadable,
        base_url_source=base_url_source,
        api_key=api_key,
        base_url=base_url,
        project=project,
        location=location,
        locality=row.locality,
        health_status=row.health_status,
        health_detail=row.health_detail or "",
        health_checked_at=row.health_checked_at,
    )


def _first_valid(check: Callable[[object], bool], *candidates: object) -> str | None:
    """The first candidate that passes ``check`` (a stored value wins over the environment;
    an invalid stored value is not silently replaced)."""
    for value in candidates:
        if value is not None and value != "":
            return str(value) if check(value) else None
    return None
