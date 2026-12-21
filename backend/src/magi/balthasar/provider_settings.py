"""Per-kind provider settings and credentials: what an administrator may store.

Settings are small, non-secret values (a project, a location, a switch). Each kind has
a closed schema: unknown keys are rejected, so nothing can be smuggled into the row.
Credentials are secrets and live in ``providers.api_key_encrypted``; for Gemini the
secret is a service-account JSON, validated and reduced to the fields that are needed.
"""

import json
import re
from collections.abc import Callable, Mapping
from typing import Any, Final

from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import load_pem_private_key

# Settings that decide where data is sent. Changing one of them for a provider that a
# collection or document allows needs ``collections.manage`` (like the base URL does).
DESTINATION_SETTINGS: Final = frozenset({"project", "location"})

API_KEY_MAX_LENGTH: Final = 2000
SERVICE_ACCOUNT_MAX_LENGTH: Final = 8192

GOOGLE_TOKEN_URI: Final = "https://oauth2.googleapis.com/token"  # noqa: S105

_PROJECT = re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]|[0-9]{6,20}")
_LOCATION = re.compile(r"[a-z][a-z0-9-]{1,30}")
_CLIENT_EMAIL = re.compile(r"[A-Za-z0-9._%+-]{1,100}@[A-Za-z0-9.-]{1,100}\.gserviceaccount\.com")
_KEY_ID = re.compile(r"[A-Za-z0-9_-]{1,100}")

Validator = Callable[[Any], Any]


def is_valid_project(value: object) -> bool:
    return isinstance(value, str) and _PROJECT.fullmatch(value) is not None


def is_valid_location(value: object) -> bool:
    return isinstance(value, str) and _LOCATION.fullmatch(value) is not None


def _flag(value: Any) -> bool:
    if not isinstance(value, bool):
        raise ValueError("must be true or false")
    return value


def _project(value: Any) -> str:
    if not is_valid_project(value):
        raise ValueError("is not a valid Google Cloud project id")
    return str(value)


def _location(value: Any) -> str:
    if not is_valid_location(value):
        raise ValueError("is not a valid Google Cloud location")
    return str(value)


# Closed schema per provider kind: setting name -> validator.
SETTINGS_SCHEMAS: Final[dict[str, dict[str, Validator]]] = {
    "claude": {},
    "openai": {},
    "openai_compatible": {"strip_reasoning": _flag},
    "gemini": {"project": _project, "location": _location, "use_adc": _flag},
}

# Settings shown to providers managers. None of them is a secret.
SAFE_SETTINGS: Final[dict[str, frozenset[str]]] = {
    kind: frozenset(schema) for kind, schema in SETTINGS_SCHEMAS.items()
}

# Kinds whose stored secret is a service-account JSON instead of an API key.
SERVICE_ACCOUNT_KINDS: Final = frozenset({"gemini"})


def validate_settings(kind: str, settings: Mapping[str, Any]) -> dict[str, Any]:
    """The settings, checked against the kind's schema. ``ValueError`` names the setting
    (never its value)."""
    schema = SETTINGS_SCHEMAS.get(kind)
    if schema is None:
        raise ValueError("this provider kind has no settings")
    clean: dict[str, Any] = {}
    for name, value in settings.items():
        validator = schema.get(name)
        if validator is None:
            raise ValueError(f"unknown setting: {name[:40]}")
        if value is None:
            continue  # null clears a setting
        try:
            clean[name] = validator(value)
        except ValueError as exc:
            raise ValueError(f"setting {name} {exc}") from None
    return clean


def destination_changes(old: Mapping[str, Any], new: Mapping[str, Any]) -> list[str]:
    """Names of the destination settings whose value differs."""
    return sorted(k for k in DESTINATION_SETTINGS if old.get(k) != new.get(k))


def strip_reasoning_enabled(settings: Mapping[str, Any]) -> bool:
    value = settings.get("strip_reasoning", True)
    return value if isinstance(value, bool) else True


# --- credentials ---------------------------------------------------------------------


class InvalidCredentials(ValueError):
    """The submitted credentials are not acceptable. The message never quotes them."""


def normalize_service_account(raw: str) -> str:
    """Validate a service-account JSON and keep only what authentication needs.

    The token endpoint is forced to Google's: the file cannot point the signed
    assertion at another host.
    """
    if len(raw) > SERVICE_ACCOUNT_MAX_LENGTH:
        raise InvalidCredentials("The service account file is too large")
    try:
        data = json.loads(raw)
    except ValueError:
        raise InvalidCredentials("The service account is not valid JSON") from None
    if not isinstance(data, dict) or data.get("type") != "service_account":
        raise InvalidCredentials("The file is not a service account key")
    email = data.get("client_email")
    key_id = data.get("private_key_id")
    pem = data.get("private_key")
    if not isinstance(email, str) or _CLIENT_EMAIL.fullmatch(email) is None:
        raise InvalidCredentials("The service account has no valid client_email")
    if not isinstance(key_id, str) or _KEY_ID.fullmatch(key_id) is None:
        raise InvalidCredentials("The service account has no valid private_key_id")
    if not isinstance(pem, str) or len(pem) > 4096:
        raise InvalidCredentials("The service account has no valid private_key")
    token_uri = data.get("token_uri")
    if token_uri is not None and token_uri != GOOGLE_TOKEN_URI:
        raise InvalidCredentials("The service account token_uri is not Google's")
    try:
        key = load_pem_private_key(pem.encode("utf-8"), password=None)
    except (ValueError, TypeError):
        raise InvalidCredentials("The service account private_key cannot be read") from None
    if not isinstance(key, rsa.RSAPrivateKey):
        raise InvalidCredentials("The service account private_key is not an RSA key")
    kept: dict[str, str] = {
        "type": "service_account",
        "client_email": email,
        "private_key_id": key_id,
        "private_key": pem,
        "token_uri": GOOGLE_TOKEN_URI,
    }
    project_id = data.get("project_id")
    if isinstance(project_id, str) and is_valid_project(project_id):
        kept["project_id"] = project_id
    return json.dumps(kept, sort_keys=True)


def validate_credentials(kind: str, secret: str) -> str:
    """The value to store (encrypted) for a submitted key or service account."""
    if kind in SERVICE_ACCOUNT_KINDS:
        return normalize_service_account(secret)
    if len(secret) > API_KEY_MAX_LENGTH:
        raise InvalidCredentials("The key is too long")
    return secret
