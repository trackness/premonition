import base64
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Self

from cryptography.fernet import Fernet, MultiFernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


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
    fernet: MultiFernet

    @classmethod
    def from_secrets(cls, secrets: Sequence[str]) -> Self:
        return cls(MultiFernet(Fernet(derive_fernet_key(s)) for s in secrets))

    def encrypt(self, plaintext: str) -> bytes:
        return self.fernet.encrypt(plaintext.encode())

    def decrypt(self, token: bytes) -> str:
        return self.fernet.decrypt(token).decode()
