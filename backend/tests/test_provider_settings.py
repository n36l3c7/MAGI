"""Per-kind settings and service-account validation (no database)."""

import json

import pytest

from magi.balthasar import provider_settings as ps
from tests.service_account import SECRET_MARKER, service_account_json


def test_gemini_settings_accept_known_keys() -> None:
    assert ps.validate_settings(
        "gemini", {"project": "my-project", "location": "europe-west4", "use_adc": True}
    ) == {"project": "my-project", "location": "europe-west4", "use_adc": True}
    assert ps.validate_settings("gemini", {"project": None, "use_adc": False}) == {"use_adc": False}
    assert ps.validate_settings("gemini", {"project": "123456789012"}) == {
        "project": "123456789012"
    }


@pytest.mark.parametrize(
    ("kind", "settings"),
    [
        ("gemini", {"base_url": "https://evil.test"}),
        ("gemini", {"project": "Bad_Project"}),
        ("gemini", {"project": "a"}),
        ("gemini", {"location": "x/../y"}),
        ("gemini", {"location": "evil.test"}),
        ("gemini", {"use_adc": "true"}),
        ("claude", {"anything": 1}),
        ("openai", {"strip_reasoning": True}),
        ("openai_compatible", {"strip_reasoning": "no"}),
        ("openai_compatible", {"project": "my-project"}),
        ("nope", {}),
    ],
)
def test_unknown_keys_and_bad_values_are_rejected(kind: str, settings: dict[str, object]) -> None:
    with pytest.raises(ValueError):  # noqa: PT011
        ps.validate_settings(kind, settings)


def test_destination_settings_are_project_and_location_only() -> None:
    assert ps.destination_changes({"project": "a"}, {"project": "b", "use_adc": True}) == [
        "project"
    ]
    assert ps.destination_changes({}, {"use_adc": True}) == []
    assert ps.destination_changes({"location": "us"}, {}) == ["location"]


def test_service_account_is_reduced_to_what_authentication_needs() -> None:
    kept = json.loads(ps.normalize_service_account(service_account_json()))
    assert set(kept) == {
        "type",
        "client_email",
        "private_key_id",
        "private_key",
        "token_uri",
        "project_id",
    }
    assert kept["token_uri"] == ps.GOOGLE_TOKEN_URI


def test_service_account_without_a_token_uri_gets_googles() -> None:
    raw = json.loads(service_account_json())
    del raw["token_uri"]
    assert json.loads(ps.normalize_service_account(json.dumps(raw)))["token_uri"] == (
        ps.GOOGLE_TOKEN_URI
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"type": "authorized_user"},
        {"token_uri": "https://evil.test/token"},
        {"client_email": "someone@example.com"},
        {"client_email": "x"},
        {"private_key_id": "has spaces"},
        {"private_key": "not a pem"},
        {"private_key": 5},
        {"private_key": None},
    ],
)
def test_invalid_service_accounts_are_rejected_without_echoing_them(
    overrides: dict[str, object],
) -> None:
    with pytest.raises(ps.InvalidCredentials) as info:
        ps.normalize_service_account(service_account_json(**overrides))
    assert SECRET_MARKER not in str(info.value) and "evil" not in str(info.value)


@pytest.mark.parametrize("raw", ["", "not json", "[]", "null", '"x"', "{}"])
def test_non_service_account_documents_are_rejected(raw: str) -> None:
    with pytest.raises(ps.InvalidCredentials):
        ps.normalize_service_account(raw)


def test_oversized_service_account_is_rejected() -> None:
    padded = service_account_json(padding="x" * ps.SERVICE_ACCOUNT_MAX_LENGTH)
    with pytest.raises(ps.InvalidCredentials, match="too large"):
        ps.normalize_service_account(padded)


def test_a_non_rsa_key_is_rejected() -> None:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    pem = (
        ec.generate_private_key(ec.SECP256R1())
        .private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        .decode()
    )
    with pytest.raises(ps.InvalidCredentials, match="RSA"):
        ps.normalize_service_account(service_account_json(private_key=pem))


def test_api_keys_are_bounded_and_service_accounts_normalized() -> None:
    assert ps.validate_credentials("claude", "sk-x") == "sk-x"
    with pytest.raises(ps.InvalidCredentials):
        ps.validate_credentials("claude", "k" * (ps.API_KEY_MAX_LENGTH + 1))
    with pytest.raises(ps.InvalidCredentials):
        ps.validate_credentials("gemini", "sk-plain-key")
