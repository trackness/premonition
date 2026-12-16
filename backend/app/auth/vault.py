import base64
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Self, cast

import structlog
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.models import FplCredential, VaultKey
from app.db import SessionFactoryDep
from app.notifications.models import NotificationSink
from app.settings import SettingsDep

logger = structlog.get_logger(__name__)


class VaultStatus(StrEnum):
    READY = "READY"
    MISSING_KEY = "MISSING_KEY"
    KEY_MISMATCH = "KEY_MISMATCH"


class VaultUnavailable(Exception):
    """The vault has no usable key."""


def _derive(secret: str, length: int, info: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=None, info=info).derive(
        secret.encode()
    )


def derive_fernet_key(secret: str) -> bytes:
    """The Fernet key derived from a master key."""
    return base64.urlsafe_b64encode(_derive(secret, 32, b"premonition fernet"))


def key_fingerprint(secret: str) -> str:
    """16 hex characters naming a master key, derived apart from its Fernet key."""
    return _derive(secret, 8, b"premonition key fingerprint").hex()


@dataclass
class Vault:
    status: VaultStatus
    # The newest configured key's.
    fingerprint: str | None
    fernet: MultiFernet | None

    @classmethod
    def from_secrets(cls, secrets: Sequence[str]) -> Self:
        if not secrets:
            return cls(VaultStatus.MISSING_KEY, None, None)
        fernet = MultiFernet(Fernet(derive_fernet_key(s)) for s in secrets)
        return cls(VaultStatus.READY, key_fingerprint(secrets[0]), fernet)

    def _ready_fernet(self) -> MultiFernet:
        if self.status is not VaultStatus.READY:
            raise VaultUnavailable(self.status)
        # `from_secrets` makes every READY vault, always with a fernet.
        return cast(MultiFernet, self.fernet)

    def encrypt(self, plaintext: str) -> bytes:
        return self._ready_fernet().encrypt(plaintext.encode())

    def decrypt(self, token: bytes) -> str:
        return self._ready_fernet().decrypt(token).decode()

    def rotate(self, token: bytes) -> bytes:
        """Re-encrypt a token under the newest key."""
        return self._ready_fernet().rotate(token)


def _rotate_secrets(session: Session, vault: Vault) -> None:
    def rotate(
        row: FplCredential | NotificationSink, token: bytes | None
    ) -> bytes | None:
        if token is None:
            return None
        try:
            return vault.rotate(token)
        except InvalidToken as error:
            raise InvalidToken(
                f"{row.__tablename__} row {row.id} holds a secret no configured key decrypts"
            ) from error

    for credential in session.scalars(select(FplCredential)):
        credential.access_token = rotate(credential, credential.access_token)
        credential.refresh_token = rotate(credential, credential.refresh_token)
    for sink in session.scalars(select(NotificationSink)):
        sink.secret = rotate(sink, sink.secret)


def get_vault(settings: SettingsDep, session_factory: SessionFactoryDep) -> Vault:
    secrets = settings.master_keys()
    vault = Vault.from_secrets(secrets)
    fingerprints = [key_fingerprint(secret) for secret in secrets]
    with session_factory.begin() as session:
        stored = session.get(VaultKey, 1)
        if stored is None:
            if fingerprints:
                session.add(
                    VaultKey(
                        id=1,
                        key_fingerprint=fingerprints[0],
                        created_at=datetime.now(UTC),
                    )
                )
        elif not fingerprints:
            logger.warning(
                "vault key missing", stored_fingerprint=stored.key_fingerprint
            )
        elif stored.key_fingerprint in fingerprints[1:]:
            _rotate_secrets(session, vault)
            stored.key_fingerprint = fingerprints[0]
        elif stored.key_fingerprint != fingerprints[0]:
            logger.error(
                "vault key mismatch",
                stored_fingerprint=stored.key_fingerprint,
                configured_fingerprints=fingerprints,
            )
            vault.status = VaultStatus.KEY_MISMATCH
    return vault


VaultDep = Annotated[Vault, Depends(get_vault, scope="lifespan")]
