from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app.auth.models import FplCredential, VaultKey
from app.auth.vault import key_fingerprint

KEY = "k" * 32


@pytest.fixture
def master_key(monkeypatch, request):
    """The app starts under the parametrized key, if any: request this before `client`."""
    if request.param is not None:
        monkeypatch.setenv("PREMONITION_MASTER_KEY", request.param)


@pytest.mark.parametrize(
    ("master_key", "status", "fingerprint"),
    [
        (KEY, "READY", key_fingerprint(KEY)),
        (None, "MISSING_KEY", None),
    ],
    indirect=["master_key"],
)
def test_auth_status_reports_the_vault(master_key, client, status, fingerprint):
    response = client.get("/api/auth/status")
    assert response.status_code == 200
    assert response.json() == {
        "vault_status": status,
        "key_fingerprint": fingerprint,
        "entry_id": None,
    }


def test_auth_status_names_the_fpl_entry(client, session_factory):
    with session_factory.begin() as session:
        session.add(FplCredential(id=1, entry_id=1234, updated_at=datetime.now(UTC)))
    assert client.get("/api/auth/status").json()["entry_id"] == 1234


@pytest.mark.parametrize("master_key", ["b" * 32], indirect=True)
def test_auth_status_reports_the_stored_fingerprint_on_a_key_mismatch(
    master_key, app, session_factory
):
    with session_factory.begin() as session:
        session.add(
            VaultKey(
                id=1,
                key_fingerprint=key_fingerprint("a" * 32),
                created_at=datetime.now(UTC),
            )
        )
    with TestClient(app) as client:
        body = client.get("/api/auth/status").json()
    assert body["vault_status"] == "KEY_MISMATCH"
    assert body["key_fingerprint"] == key_fingerprint("a" * 32)
