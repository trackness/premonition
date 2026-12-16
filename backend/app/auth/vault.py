import base64
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Self

from cryptography.fernet import Fernet, MultiFernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


def derive_fernet_key(secret: str) -> bytes:
    """The Fernet key derived from a master key."""
    key = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b"premonition fernet"
    ).derive(secret.encode())
    return base64.urlsafe_b64encode(key)


def key_fingerprint(secret: str) -> str:
    """16 hex characters naming a master key, derived apart from its Fernet key."""
    return (
        HKDF(
            algorithm=hashes.SHA256(),
            length=8,
            salt=None,
            info=b"premonition key fingerprint",
        )
        .derive(secret.encode())
        .hex()
    )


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
