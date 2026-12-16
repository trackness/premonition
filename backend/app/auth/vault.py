import base64
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Self

from cryptography.fernet import Fernet, MultiFernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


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
    fernet: MultiFernet | None

    @classmethod
    def from_secrets(cls, secrets: Sequence[str]) -> Self:
        if not secrets:
            return cls(VaultStatus.MISSING_KEY, None)
        fernet = MultiFernet(Fernet(derive_fernet_key(s)) for s in secrets)
        return cls(VaultStatus.READY, fernet)

    def _ready_fernet(self) -> MultiFernet:
        if self.status is not VaultStatus.READY or self.fernet is None:
            raise VaultUnavailable(self.status)
        return self.fernet

    def encrypt(self, plaintext: str) -> bytes:
        return self._ready_fernet().encrypt(plaintext.encode())

    def decrypt(self, token: bytes) -> str:
        return self._ready_fernet().decrypt(token).decode()
