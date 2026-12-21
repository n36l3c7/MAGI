"""A throwaway service-account key for tests (generated, never a real credential)."""

import json
from functools import lru_cache

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

# Present in the generated PEM: tests look for it in logs, responses and the database.
SECRET_MARKER = "BEGIN PRIVATE KEY"  # noqa: S105


@lru_cache
def _pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


def service_account_json(**overrides: object) -> str:
    data: dict[str, object] = {
        "type": "service_account",
        "project_id": "my-project",
        "private_key_id": "abc123def456",
        "private_key": _pem(),
        "client_email": "magi@my-project.iam.gserviceaccount.com",
        "client_id": "1234567890",
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
        "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
        "client_x509_cert_url": "https://www.googleapis.com/robot/v1/metadata/x509/magi",
        "universe_domain": "googleapis.com",
    }
    data.update(overrides)
    return json.dumps(data)
