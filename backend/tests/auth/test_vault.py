import re

import pytest
from sqlalchemy import select

from app.auth.models import VaultKey
from app.auth.vault import (
    Vault,
    VaultStatus,
    VaultUnavailable,
    derive_fernet_key,
    key_fingerprint,
)

OLD_KEY = "o" * 32
NEW_KEY = "n" * 32


@pytest.fixture
def master_key(monkeypatch):
    """The app starts under NEW_KEY: request this before `settings` or `client`."""
    monkeypatch.setenv("PREMONITION_MASTER_KEY", NEW_KEY)


def test_encrypted_text_decrypts():
    vault = Vault.from_secrets([NEW_KEY])
    token = vault.encrypt("an access token")
    assert token != b"an access token"
    assert vault.decrypt(token) == "an access token"


def test_the_fingerprint_is_sixteen_hex_characters_per_key():
    fingerprint = key_fingerprint(NEW_KEY)
    assert re.fullmatch("[0-9a-f]{16}", fingerprint)
    assert key_fingerprint(NEW_KEY) == fingerprint
    assert key_fingerprint(OLD_KEY) != fingerprint
    assert fingerprint not in derive_fernet_key(NEW_KEY).decode()


def test_older_keys_still_decrypt_and_the_newest_encrypts():
    rotated = Vault.from_secrets([NEW_KEY, OLD_KEY])
    old_token = Vault.from_secrets([OLD_KEY]).encrypt("an old token")
    assert rotated.decrypt(old_token) == "an old token"
    new_token = rotated.encrypt("a new token")
    assert Vault.from_secrets([NEW_KEY]).decrypt(new_token) == "a new token"


def test_without_a_key_the_vault_refuses_work():
    vault = Vault.from_secrets([])
    assert vault.status is VaultStatus.MISSING_KEY
    with pytest.raises(VaultUnavailable):
        vault.encrypt("an access token")
    with pytest.raises(VaultUnavailable):
        vault.decrypt(Vault.from_secrets([NEW_KEY]).encrypt("an access token"))


def test_first_start_records_the_fingerprint(master_key, client, session_factory):
    with session_factory() as session:
        stored = session.scalars(select(VaultKey.key_fingerprint)).all()
    assert stored == [key_fingerprint(NEW_KEY)]
