import threading
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import httpx2
import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient
from sqlalchemy import Engine, event, select, text

from app.auth.keep_alive import (
    NotSignedIn,
    RefreshLockDep,
    SignInExpired,
    get_access_token,
)
from app.auth.models import FplCredential
from app.auth.vault import Vault, VaultDep, VaultUnavailable
from app.db import SessionFactoryDep
from app.fpl.client import FplClientDep
from app.fpl.freshness import current_time
from app.fpl.models import League, LeagueType
from app.fpl.router import NowDep
from app.settings import get_settings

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


token_callers = APIRouter()


@token_callers.get("/test/access-token")
async def read_access_token(
    fpl: FplClientDep,
    session_factory: SessionFactoryDep,
    vault: VaultDep,
    lock: RefreshLockDep,
    now: NowDep,
) -> list[str]:
    """Stands in for code that needs a token, and reports what it was given."""
    try:
        token = await get_access_token(fpl, session_factory, vault, lock, now)
    except (NotSignedIn, SignInExpired, VaultUnavailable) as error:
        return ["error", type(error).__name__]
    return ["token", token]


DUE = timedelta(minutes=10)
NOT_YET_DUE = timedelta(minutes=10, seconds=1)
STORED_TOKEN = ["token", "made-up-access-token"]
NEW_TOKEN = ["token", "made-up-next-access-token"]


@pytest.mark.parametrize(
    ("stored", "expires_in", "lapsed", "ready", "given", "sends"),
    [
        ("tokens", NOT_YET_DUE, False, True, STORED_TOKEN, 0),
        ("tokens", DUE, False, True, NEW_TOKEN, 1),
        (None, DUE, False, True, ["error", "NotSignedIn"], 0),
        ("entry", DUE, False, True, ["error", "NotSignedIn"], 0),
        ("entry", DUE, False, False, ["error", "NotSignedIn"], 0),
        ("tokens", timedelta(hours=1), True, True, ["error", "SignInExpired"], 0),
        ("tokens", DUE, False, False, ["error", "VaultUnavailable"], 0),
    ],
    ids=[
        "not-yet-due",
        "due",
        "no-row",
        "entry-without-tokens",
        "entry-without-tokens-or-key",
        "lapsed",
        "no-key",
    ],
)
def test_a_caller_is_given_a_valid_access_token_or_told_why_there_is_none(
    request,
    session_factory,
    offline_fpl,
    stored,
    expires_in,
    lapsed,
    ready,
    given,
    sends,
):
    # `session_factory` has built `app`: the key takes effect because the settings cache
    # is cleared before `TestClient(app)` starts the lifespan.
    if ready:
        request.getfixturevalue("master_key")
        get_settings.cache_clear()
    app = request.getfixturevalue("app")
    app.include_router(token_callers)
    now = datetime(2027, 3, 13, 15, 0, tzinfo=UTC)
    app.dependency_overrides[current_time] = lambda: now
    vault = Vault.from_secrets([KEY])
    if stored:
        tokens = stored == "tokens"
        with session_factory.begin() as session:
            session.add(
                FplCredential(
                    id=1,
                    entry_id=1234,
                    oidc_authority=AUTHORITY if tokens else None,
                    oidc_client_id="made-up-client" if tokens else None,
                    access_token=vault.encrypt("made-up-access-token")
                    if tokens
                    else None,
                    refresh_token=vault.encrypt("made-up-refresh-token")
                    if tokens
                    else None,
                    expires_at=now + expires_in if tokens else None,
                    lapsed_at=now - timedelta(hours=1) if lapsed else None,
                    updated_at=now - timedelta(hours=8),
                )
            )
    offline_fpl.answer(f"{AUTHORITY}/token", TOKENS, method="POST")

    with TestClient(app) as client:
        assert client.get("/test/access-token").json() == given
        assert len(offline_fpl.requests) == sends
        if lapsed:
            # The manual refresh is told the same, and sends nothing either.
            response = client.post("/api/auth/refresh")
            assert response.status_code == 409
            assert response.json()["detail"] == "SIGN_IN_EXPIRED"
            assert not offline_fpl.requests


@pytest.mark.parametrize("entry", [False, True], ids=["no-row", "entry-without-tokens"])
def test_a_manual_refresh_without_a_sign_in_answers_that_nobody_is_signed_in(
    master_key, app, session_factory, offline_fpl, entry
):
    if entry:
        # Connected by its public ID only.
        with session_factory.begin() as session:
            session.add(
                FplCredential(
                    id=1,
                    entry_id=1234,
                    updated_at=datetime(2027, 3, 13, 7, 0, tzinfo=UTC),
                )
            )

    # An unhandled exception is then answered, as a server does it.
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/api/auth/refresh")

    assert response.status_code == 409
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["detail"] == "NOT_SIGNED_IN"
    declared = app.openapi()["paths"]["/api/auth/refresh"]["post"]["responses"]
    assert "409" in declared
    assert not offline_fpl.requests
