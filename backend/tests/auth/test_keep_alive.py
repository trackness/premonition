import threading
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import httpx2
import pytest
from sqlalchemy import Engine, event, select, text

from app.auth.models import FplCredential
from app.auth.vault import Vault
from app.fpl.freshness import current_time
from app.fpl.models import League, LeagueType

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


@pytest.mark.parametrize(
    ("status_code", "error", "lapses"),
    [
        (400, "invalid_grant", True),
        (400, "invalid_request", False),
        (401, "invalid_grant", False),
    ],
    ids=["invalid-grant", "another-error", "another-status"],
)
def test_a_refresh_answered_with_400_invalid_grant_is_a_lapse(
    master_key,
    app,
    client,
    session_factory,
    offline_fpl,
    logs,
    status_code,
    error,
    lapses,
):
    now = datetime(2027, 3, 13, 15, 0, tzinfo=UTC)
    before = now - timedelta(hours=8)
    app.dependency_overrides[current_time] = lambda: now
    vault = Vault.from_secrets([KEY])
    with session_factory.begin() as session:
        session.add(
            FplCredential(
                id=1,
                entry_id=1234,
                oidc_authority=AUTHORITY,
                oidc_client_id="made-up-client",
                access_token=vault.encrypt("made-up-access-token"),
                refresh_token=vault.encrypt("leaked-refresh-token"),
                expires_at=now + timedelta(minutes=5),
                updated_at=before,
            )
        )
        session.add_all(
            League(
                id=id,
                name=f"Made-up League {id}",
                league_type=LeagueType.CLASSIC,
                selected=selected,
            )
            for id, selected in [(80_000_001, True), (80_000_002, False)]
        )
        # Notes a write that dates the lapse apart from the time of the update.
        session.execute(text("CREATE TABLE dated_apart (credential INTEGER)"))
        session.execute(
            text(
                "CREATE TRIGGER dated_together AFTER UPDATE ON fpl_credential "
                "WHEN (NEW.updated_at IS NOT OLD.updated_at) "
                "<> (NEW.lapsed_at IS NOT OLD.lapsed_at) "
                "BEGIN INSERT INTO dated_apart VALUES (NEW.id); END"
            )
        )
    # RFC 6749 section 5.2. The description repeats the token, which must go no further.
    offline_fpl.answer(
        f"{AUTHORITY}/token",
        httpx2.Response(
            status_code,
            json={
                "error": error,
                "error_description": "The token leaked-refresh-token is refused.",
            },
        ),
        method="POST",
    )

    response = client.post("/api/auth/refresh")
    status = client.get("/api/auth/status").json()

    assert (response.status_code == 409) is lapses
    if lapses:
        assert response.headers["content-type"] == "application/problem+json"
        assert response.json()["detail"] == "SIGN_IN_EXPIRED"
        declared = app.openapi()["paths"]["/api/auth/refresh"]["post"]["responses"]
        assert "409" in declared
    assert "leaked-" not in response.text + str(logs())
    assert status["sign_in_status"] == ("EXPIRED" if lapses else "SIGNED_IN")
    assert status["entry_id"] == 1234
    lapsed_at = status["lapsed_at"] and datetime.fromisoformat(status["lapsed_at"])
    assert lapsed_at == (now if lapses else None)
    with session_factory() as session:
        credential = session.get_one(FplCredential, 1)
        leagues = session.execute(select(League.id, League.selected)).all()
        dated_apart = session.scalar(text("SELECT count(*) FROM dated_apart"))
    assert credential.updated_at == (now if lapses else before)
    assert dated_apart == 0
    assert sorted(leagues) == [(80_000_001, True), (80_000_002, False)]


@contextmanager
def credential_reads() -> Generator[threading.Event]:
    """Set once any engine has read the stored sign-in."""
    read = threading.Event()

    def note(connection, cursor, statement, *args) -> None:
        if statement.startswith("SELECT") and "fpl_credential" in statement:
            read.set()

    event.listen(Engine, "after_cursor_execute", note)
    try:
        yield read
    finally:
        event.remove(Engine, "after_cursor_execute", note)


TOKENS = httpx2.Response(
    200,
    json={
        "access_token": "made-up-next-access-token",
        "token_type": "Bearer",
        "expires_in": 28800,
        "refresh_token": "made-up-next-refresh-token",
    },
)
REFUSAL = httpx2.Response(400, json={"error": "invalid_grant"})


@pytest.mark.parametrize(
    ("answer", "lapses"), [(TOKENS, False), (REFUSAL, True)], ids=["rotated", "lapsed"]
)
def test_refreshes_that_fall_together_redeem_the_refresh_token_once(
    master_key, app, client, session_factory, offline_fpl, answer, lapses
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
                expires_at=now + timedelta(minutes=5),
                updated_at=now - timedelta(hours=8),
            )
        )
    url = f"{AUTHORITY}/token"
    # A refresh token is good for one use: redeeming it again is refused.
    offline_fpl.answer(url, answer, REFUSAL, method="POST")
    hold = offline_fpl.hold(url, "POST")

    with ThreadPoolExecutor() as threads:
        try:
            first = threads.submit(client.post, "/api/auth/refresh")
            assert hold.arrived.wait(5)
            with credential_reads() as read:
                second = threads.submit(client.post, "/api/auth/refresh")
                # It has found the token due while the first one is still redeeming it.
                assert read.wait(5)
        finally:
            hold.release()
        responses = [first.result(), second.result()]

    assert len(offline_fpl.requests) == 1
    if lapses:
        assert [(r.status_code, r.json()["detail"]) for r in responses] == [
            (409, "SIGN_IN_EXPIRED")
        ] * 2
    else:
        assert [r.status_code for r in responses] == [200, 200]
        assert [datetime.fromisoformat(r.json()["expires_at"]) for r in responses] == [
            now + timedelta(seconds=28800)
        ] * 2
        with session_factory() as session:
            credential = session.get_one(FplCredential, 1)
        assert vault.decrypt(credential.access_token) == "made-up-next-access-token"
        assert vault.decrypt(credential.refresh_token) == "made-up-next-refresh-token"
