import pytest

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
