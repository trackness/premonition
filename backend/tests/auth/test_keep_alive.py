from datetime import UTC, datetime, timedelta

import httpx2
import pytest

from app.auth.models import FplCredential
from app.auth.vault import Vault
from app.fpl.freshness import current_time

KEY = "k" * 32
AUTHORITY = "https://account.premierleague.com/as"


@pytest.fixture
def master_key(monkeypatch):
    """The app starts under `KEY`: request this before `client`."""
    monkeypatch.setenv("PREMONITION_MASTER_KEY", KEY)


def test_a_token_answer_without_a_refresh_token_keeps_the_old_one(
    master_key, app, client, session_factory, offline_fpl
):
    now = datetime(2027, 3, 13, 15, 0, tzinfo=UTC)
    app.dependency_overrides[current_time] = lambda: now
    vault = Vault.from_secrets([KEY])
    with session_factory.begin() as session:
        session.add(
            FplCredential(
                id=1,
                oidc_authority=AUTHORITY,
                oidc_client_id="made-up-client",
                access_token=vault.encrypt("made-up-access-token"),
                refresh_token=vault.encrypt("made-up-refresh-token"),
                expires_at=now,
                updated_at=now - timedelta(hours=8),
            )
        )
    # RFC 6749 section 5.1 makes `refresh_token` optional.
    offline_fpl.answer(
        f"{AUTHORITY}/token",
        httpx2.Response(
            200,
            json={
                "access_token": "made-up-next-access-token",
                "token_type": "Bearer",
                "expires_in": 28800,
            },
        ),
        method="POST",
    )

    response = client.post("/api/auth/refresh")

    assert response.status_code == 200
    with session_factory() as session:
        credential = session.get_one(FplCredential, 1)
    assert vault.decrypt(credential.refresh_token) == "made-up-refresh-token"
    assert vault.decrypt(credential.access_token) == "made-up-next-access-token"
    assert credential.expires_at == now + timedelta(seconds=28800)
