"""Re-encryption of every stored secret after ``MAGI_SECRET_KEY`` changed.

While ``MAGI_SECRET_KEY_PREVIOUS`` holds the old key, secrets are read with either key and
written with the new one. ``rotate`` reads every stored secret and writes it again with the
new key, in the caller's transaction: one that neither key can read stops the rotation, and
nothing is changed.

Login tokens, API keys and recovery codes are stored as hashes and do not depend on the key.
"""

from dataclasses import dataclass

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar.models import ProviderRow
from magi.balthasar.provider_config import decrypt_api_key, encrypt_api_key
from magi.casper import mail, security
from magi.casper.models import User
from magi.casper.security import SecretDecryptionError
from magi.integrations import nik
from magi.integrations.models import Integration

# Every column holding a value encrypted with the key.
ENCRYPTED_COLUMNS = frozenset(
    {
        "users.totp_secret_encrypted",
        "providers.api_key_encrypted",
        "integrations.api_key_encrypted",
        "mail_settings.password_encrypted",
    }
)


class RotationError(Exception):
    """A stored secret cannot be read with either key. The message is safe to show."""


@dataclass(frozen=True)
class Rotated:
    providers: int
    authenticators: int
    integrations: int = 0
    mail: int = 0


async def rotate(db: AsyncSession) -> Rotated:
    """Encrypt every stored secret with the current key. The caller commits."""
    providers = (
        await db.execute(
            select(ProviderRow.id, ProviderRow.api_key_encrypted)
            .where(ProviderRow.api_key_encrypted.is_not(None))
            .order_by(ProviderRow.id)
            .with_for_update()
        )
    ).all()
    users = (
        await db.execute(
            select(User.id, User.totp_secret_encrypted)
            .where(User.totp_secret_encrypted.is_not(None))
            .order_by(User.id)
            .with_for_update()
        )
    ).all()
    integrations = (
        await db.execute(
            select(Integration.id, Integration.kind, Integration.api_key_encrypted)
            .where(Integration.api_key_encrypted.is_not(None))
            .order_by(Integration.id)
            .with_for_update()
        )
    ).all()
    for provider_id, stored in providers:
        assert stored is not None  # noqa: S101 - selected above
        try:
            fresh = encrypt_api_key(provider_id, decrypt_api_key(provider_id, stored))
        except SecretDecryptionError as exc:
            raise RotationError(
                f"The credential of provider {provider_id!r} cannot be read with either key"
            ) from exc
        # Not an edit of the provider: ``updated_at`` stays.
        await db.execute(
            update(ProviderRow)
            .where(ProviderRow.id == provider_id)
            .values(api_key_encrypted=fresh, updated_at=ProviderRow.updated_at)
        )
    for user_id, stored in users:
        assert stored is not None  # noqa: S101 - selected above
        try:
            fresh = security.rotate_totp_secret(stored)
        except SecretDecryptionError as exc:
            raise RotationError(
                f"The authenticator of user {user_id} cannot be read with either key"
            ) from exc
        await db.execute(
            update(User)
            .where(User.id == user_id)
            .values(totp_secret_encrypted=fresh, updated_at=User.updated_at)
        )
    for integration_id, kind, stored in integrations:
        assert stored is not None  # noqa: S101 - selected above
        try:
            fresh = nik.encrypt_key(integration_id, nik.decrypt_key(integration_id, stored))
        except SecretDecryptionError as exc:
            raise RotationError(
                f"The credential of integration {kind!r} cannot be read with either key"
            ) from exc
        await db.execute(
            update(Integration)
            .where(Integration.id == integration_id)
            .values(api_key_encrypted=fresh, updated_at=Integration.updated_at)
        )
    # Queued recovery mails are not rewritten: they live 30 minutes.
    server = await mail.load(db, lock=True)
    stored_password = None if server is None else server.password_encrypted
    if server is not None and stored_password is not None:
        try:
            fresh = mail.encrypt_password(mail.decrypt_password(stored_password))
        except SecretDecryptionError as exc:
            raise RotationError(
                "The password of the SMTP server cannot be read with either key"
            ) from exc
        server.password_encrypted = fresh
        await db.flush()
    return Rotated(len(providers), len(users), len(integrations), int(stored_password is not None))
