import re
from datetime import UTC, datetime

import pytest
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from sqlalchemy import select

from app.auth.models import FplCredential, VaultKey
from app.auth.vault import (
    Vault,
    VaultStatus,
    VaultUnavailable,
    derive_fernet_key,
    get_vault,
    key_fingerprint,
)
from app.notifications.models import NotificationSink, Severity, SinkKind
from app.settings import get_settings

OLD_KEY = "o" * 32
NEW_KEY = "n" * 32


@pytest.fixture
def master_key(monkeypatch):
    """The app starts under NEW_KEY: request this before `settings` or `client`."""
    monkeypatch.setenv("PREMONITION_MASTER_KEY", NEW_KEY)


def stored_fingerprints(session_factory) -> list[str]:
    with session_factory() as session:
        return list(session.scalars(select(VaultKey.key_fingerprint)))


def record_fingerprint(session_factory, secret: str) -> None:
    with session_factory.begin() as session:
        session.add(
            VaultKey(
                id=1,
                key_fingerprint=key_fingerprint(secret),
                created_at=datetime.now(UTC),
            )
        )


def start_rotating(monkeypatch, session_factory) -> Vault:
    """Start under NEW_KEY with OLD_KEY, the recorded key, kept to decrypt."""
    monkeypatch.setenv("PREMONITION_MASTER_KEY", f"{NEW_KEY},{OLD_KEY}")
    get_settings.cache_clear()
    return get_vault(get_settings(), session_factory)


def test_encrypted_text_decrypts():
    vault = Vault.from_secrets([NEW_KEY])
    token = vault.encrypt("an access token")
    assert token != b"an access token"
    assert vault.decrypt(token) == "an access token"


def test_the_fingerprint_is_sixteen_hex_characters_per_key():
    fingerprint = key_fingerprint(NEW_KEY)
    assert re.fullmatch("[0-9a-f]{16}", fingerprint)
    assert key_fingerprint(OLD_KEY) != fingerprint
    assert fingerprint not in derive_fernet_key(NEW_KEY).decode()


def test_a_master_key_derives_the_same_keys_on_every_install():
    assert derive_fernet_key(NEW_KEY) == b"LmY6GWUoFSGRgQL-B2leSfGqTy7Oc04N1Yyu_iQ3op0="
    assert key_fingerprint(NEW_KEY) == "d14fc4be2aaf04a5"


def test_older_keys_still_decrypt_and_the_newest_encrypts():
    rotated = Vault.from_secrets([NEW_KEY, OLD_KEY])
    old_token = Vault.from_secrets([OLD_KEY]).encrypt("an old token")
    assert rotated.decrypt(old_token) == "an old token"
    new_token = rotated.encrypt("a new token")
    assert Vault.from_secrets([NEW_KEY]).decrypt(new_token) == "a new token"


def test_without_a_key_the_vault_refuses_work():
    vault = Vault.from_secrets([])
    assert vault.status is VaultStatus.MISSING_KEY
    with pytest.raises(VaultUnavailable, match="MISSING_KEY"):
        vault.encrypt("an access token")
    with pytest.raises(VaultUnavailable, match="MISSING_KEY"):
        vault.decrypt(Vault.from_secrets([NEW_KEY]).encrypt("an access token"))


@pytest.mark.parametrize("status", [VaultStatus.MISSING_KEY, VaultStatus.KEY_MISMATCH])
def test_a_vault_that_is_not_ready_refuses_work_even_holding_a_key(status):
    vault = Vault(status, None, MultiFernet([Fernet(derive_fernet_key(NEW_KEY))]))
    token = Vault.from_secrets([NEW_KEY]).encrypt("an access token")
    with pytest.raises(VaultUnavailable, match=status.value):
        vault.encrypt("an access token")
    with pytest.raises(VaultUnavailable, match=status.value):
        vault.decrypt(token)
    with pytest.raises(VaultUnavailable, match=status.value):
        vault.rotate(token)


def test_first_start_records_the_fingerprint(master_key, client, session_factory):
    assert stored_fingerprints(session_factory) == [key_fingerprint(NEW_KEY)]


def test_a_start_under_another_key_is_a_key_mismatch(
    master_key, settings, session_factory, logs
):
    record_fingerprint(session_factory, OLD_KEY)
    vault = get_vault(settings, session_factory)
    assert vault.status is VaultStatus.KEY_MISMATCH
    assert stored_fingerprints(session_factory) == [key_fingerprint(OLD_KEY)]
    [event] = [event for event in logs() if event["event"] == "vault key mismatch"]
    assert event["level"] == "error"
    assert event["stored_fingerprint"] == key_fingerprint(OLD_KEY)
    assert event["configured_fingerprints"] == [key_fingerprint(NEW_KEY)]
    with pytest.raises(VaultUnavailable, match="KEY_MISMATCH"):
        vault.encrypt("an access token")
    with pytest.raises(VaultUnavailable, match="KEY_MISMATCH"):
        vault.decrypt(Vault.from_secrets([NEW_KEY]).encrypt("an access token"))


def test_starting_without_a_key_does_not_fail(client, settings, session_factory, logs):
    assert client.get("/healthz").status_code == 200
    assert get_vault(settings, session_factory).status is VaultStatus.MISSING_KEY
    assert not [event for event in logs() if event["level"] == "warning"]

    record_fingerprint(session_factory, OLD_KEY)
    assert get_vault(settings, session_factory).status is VaultStatus.MISSING_KEY
    [event] = [event for event in logs() if event["level"] == "warning"]
    assert event["event"] == "vault key missing"
    assert event["stored_fingerprint"] == key_fingerprint(OLD_KEY)


def a_credential(token: bytes) -> FplCredential:
    return FplCredential(id=1, access_token=token, updated_at=datetime.now(UTC))


def a_sink(token: bytes) -> NotificationSink:
    return NotificationSink(
        kind=SinkKind.NTFYS,
        host="ntfy.example.com",
        topic="premonition",
        secret=token,
        min_severity=Severity.INFO,
        enabled=True,
    )


def test_a_rotated_key_reencrypts_secrets_and_moves_the_fingerprint(
    monkeypatch, session_factory
):
    old = Vault.from_secrets([OLD_KEY])
    record_fingerprint(session_factory, OLD_KEY)
    with session_factory.begin() as session:
        session.add(
            FplCredential(
                id=1,
                access_token=old.encrypt("an access token"),
                refresh_token=old.encrypt("a refresh token"),
                updated_at=datetime.now(UTC),
            )
        )
        session.add(a_sink(old.encrypt("a sink secret")))

    assert start_rotating(monkeypatch, session_factory).status is VaultStatus.READY

    assert stored_fingerprints(session_factory) == [key_fingerprint(NEW_KEY)]
    new = Vault.from_secrets([NEW_KEY])
    with session_factory() as session:
        credential = session.get_one(FplCredential, 1)
        sink = session.scalars(select(NotificationSink)).one()
    assert new.decrypt(credential.access_token) == "an access token"
    assert new.decrypt(credential.refresh_token) == "a refresh token"
    assert new.decrypt(sink.secret) == "a sink secret"


def test_rotation_leaves_an_absent_secret_absent(monkeypatch, session_factory):
    record_fingerprint(session_factory, OLD_KEY)
    with session_factory.begin() as session:
        session.add(FplCredential(id=1, updated_at=datetime.now(UTC)))

    assert start_rotating(monkeypatch, session_factory).status is VaultStatus.READY

    with session_factory() as session:
        credential = session.get_one(FplCredential, 1)
    assert credential.access_token is None
    assert credential.refresh_token is None


def test_a_start_under_the_recorded_key_leaves_secrets_as_stored(
    master_key, settings, session_factory
):
    token = Vault.from_secrets([NEW_KEY]).encrypt("an access token")
    record_fingerprint(session_factory, NEW_KEY)
    with session_factory.begin() as session:
        session.add(a_credential(token))

    assert get_vault(settings, session_factory).status is VaultStatus.READY

    with session_factory() as session:
        assert session.get_one(FplCredential, 1).access_token == token


@pytest.mark.parametrize(
    ("table", "row"),
    [("fpl_credential", a_credential), ("notification_sink", a_sink)],
)
def test_a_secret_no_key_decrypts_names_its_row(
    monkeypatch, session_factory, table, row
):
    token = Vault.from_secrets(["x" * 32]).encrypt("a secret")
    record_fingerprint(session_factory, OLD_KEY)
    with session_factory.begin() as session:
        session.add(row(token))

    with pytest.raises(InvalidToken, match=rf"{table} row 1\b") as raised:
        start_rotating(monkeypatch, session_factory)

    assert token.decode() not in str(raised.value)


def test_the_vault_carries_the_newest_key_fingerprint(
    master_key, settings, session_factory
):
    assert Vault.from_secrets([NEW_KEY, OLD_KEY]).fingerprint == key_fingerprint(
        NEW_KEY
    )
    assert Vault.from_secrets([]).fingerprint is None
    record_fingerprint(session_factory, OLD_KEY)
    assert get_vault(settings, session_factory).fingerprint == key_fingerprint(NEW_KEY)
