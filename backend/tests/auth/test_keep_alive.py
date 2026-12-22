import threading
from collections.abc import Callable, Generator
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from queue import Queue

import httpx2
import pytest
from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_EXECUTED
from apscheduler.job import Job
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, event, select, text

from app.auth.keep_alive import (
    NotSignedIn,
    RefreshLockDep,
    SignInExpired,
    get_access_token,
    get_refresh_lock,
)
from app.auth.models import FplCredential, VaultKey
from app.auth.vault import Vault, VaultDep, VaultUnavailable, key_fingerprint
from app.db import SessionFactoryDep
from app.fpl.client import FplClientDep
from app.fpl.freshness import NowDep, current_time, get_clock
from app.leagues.models import League, LeagueType
from app.scheduler.lifespan import get_scheduler
from app.settings import get_settings
from tests.auth.sign_ins import WatchedLock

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


FIVE_MINUTES = timedelta(minutes=5)


@contextmanager
def running_five_minute_jobs(
    app: FastAPI, clients: list[TestClient] | None = None
) -> Generator[Callable[[], None]]:
    """The started application, as a function that runs the jobs due every 5 minutes.

    The application's client is added to `clients`.
    """
    schedulers: list[AsyncIOScheduler] = []
    finished = Queue()

    def kept_scheduler() -> AsyncIOScheduler:
        scheduler = get_scheduler()
        scheduler.add_listener(finished.put, EVENT_JOB_EXECUTED | EVENT_JOB_ERROR)
        schedulers.append(scheduler)
        return scheduler

    def interval(job: Job) -> timedelta:
        first = job.next_run_time
        return job.trigger.get_next_fire_time(first, first) - first

    app.dependency_overrides[get_scheduler] = kept_scheduler
    before = datetime.now(UTC)
    with TestClient(app) as client:
        after = datetime.now(UTC)
        if clients is not None:
            clients.append(client)
        (scheduler,) = schedulers
        jobs = [job for job in scheduler.get_jobs() if interval(job) == FIVE_MINUTES]
        assert jobs
        # The first run is one interval after the start, not at the start.
        assert all(
            before + FIVE_MINUTES <= job.next_run_time <= after + FIVE_MINUTES
            for job in jobs
        )

        def run() -> None:
            for job in jobs:
                job.modify(next_run_time=datetime.now(UTC))
                assert finished.get(timeout=10).exception is None

        yield run


def test_a_manual_refresh_during_that_of_the_job_waits_for_its_tokens(
    master_key, app, session_factory, offline_fpl
):
    now = datetime(2027, 3, 13, 15, 0, tzinfo=UTC)
    app.dependency_overrides[current_time] = lambda: now
    app.dependency_overrides[get_clock] = lambda: lambda: now
    lock = WatchedLock()

    async def watched_lock():
        yield lock

    app.dependency_overrides[get_refresh_lock] = watched_lock
    vault = Vault.from_secrets([KEY])
    with session_factory.begin() as session:
        session.add(
            FplCredential(
                id=1,
                entry_id=1234,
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
    offline_fpl.answer(url, TOKENS, REFUSAL, method="POST")
    held = offline_fpl.hold(url, "POST")

    clients: list[TestClient] = []
    with (
        running_five_minute_jobs(app, clients) as run,
        ThreadPoolExecutor() as threads,
    ):
        try:
            scheduled = threads.submit(run)
            assert held.arrived.wait(5)
            # FPL answers any later request at once.
            offline_fpl.hold(url, "POST").release()
            manual = threads.submit(clients[0].post, "/api/auth/refresh")
            # It now waits for the job, or has been answered without waiting.
            assert wait(
                [manual, lock.waited_for], timeout=5, return_when=FIRST_COMPLETED
            ).done
        finally:
            held.release()
        scheduled.result(10)
        response = manual.result(5)

    assert response.status_code == 200
    assert datetime.fromisoformat(response.json()["expires_at"]) == (
        now + timedelta(seconds=28800)
    )
    assert len(offline_fpl.requests) == 1
    with session_factory() as session:
        credential = session.get_one(FplCredential, 1)
    assert credential.lapsed_at is None
    assert vault.decrypt(credential.refresh_token) == "made-up-next-refresh-token"


# What the body of a failing answer repeats, which must go no further.
ECHO = "The token leaked-refresh-token is refused."


def refused(error: str) -> httpx2.Response:
    return httpx2.Response(400, json={"error": error, "error_description": ECHO})


def stored_rows(session_factory) -> list[tuple]:
    with session_factory() as session:
        return [
            tuple(row) for row in session.execute(select(FplCredential.__table__)).all()
        ]


@pytest.mark.parametrize(
    ("stored", "key", "answer", "sends", "failure", "lapses"),
    [
        (None, KEY, None, [0, 0], None, False),
        ("entry", KEY, None, [0, 0], None, False),
        ("tokens", None, None, [0, 0], None, False),
        ("tokens", "b" * 32, None, [0, 0], None, False),
        ("tokens", KEY, httpx2.ConnectError("refused"), [1, 2], "ConnectError", False),
        (
            "tokens",
            KEY,
            httpx2.Response(503, text=ECHO),
            [1, 2],
            "FplGameUpdating",
            False,
        ),
        (
            "tokens",
            KEY,
            httpx2.Response(200, html=ECHO),
            [1, 2],
            "FplGameUpdating",
            False,
        ),
        ("tokens", KEY, refused("invalid_request"), [1, 2], "HTTPStatusError", False),
        (
            "tokens",
            KEY,
            httpx2.Response(
                500, json={"error": "server_error", "error_description": ECHO}
            ),
            [1, 2],
            "HTTPStatusError",
            False,
        ),
        # Neither body is a refusal that could say `invalid_grant`.
        (
            "tokens",
            KEY,
            httpx2.Response(400, text=ECHO),
            [1, 2],
            "HTTPStatusError",
            False,
        ),
        (
            "tokens",
            KEY,
            httpx2.Response(400, json={"error_description": ECHO}),
            [1, 2],
            "HTTPStatusError",
            False,
        ),
        ("tokens", KEY, refused("invalid_grant"), [1, 1], None, True),
    ],
    ids=[
        "no-row",
        "entry-without-tokens",
        "missing-key",
        "key-mismatch",
        "network-error",
        "503",
        "html-page",
        "another-error",
        "server-error",
        "400-not-json",
        "400-without-error",
        "lapse",
    ],
)
def test_the_refresh_job_copes_with_having_no_sign_in_and_with_a_refresh_that_fails(
    monkeypatch,
    app,
    session_factory,
    offline_fpl,
    logs,
    stored,
    key,
    answer,
    sends,
    failure,
    lapses,
):
    # Read when the application starts.
    if key:
        monkeypatch.setenv("PREMONITION_MASTER_KEY", key)
    get_settings.cache_clear()
    first_run = datetime(2027, 3, 13, 15, 0, tzinfo=UTC)
    now = first_run
    app.dependency_overrides[get_clock] = lambda: lambda: now
    vault = Vault.from_secrets([KEY])
    with session_factory.begin() as session:
        session.add(
            VaultKey(id=1, key_fingerprint=key_fingerprint(KEY), created_at=first_run)
        )
        if stored:
            tokens = stored == "tokens"
            session.add(
                FplCredential(
                    id=1,
                    entry_id=1234,
                    oidc_authority=AUTHORITY if tokens else None,
                    oidc_client_id="made-up-client" if tokens else None,
                    access_token=vault.encrypt("leaked-access-token")
                    if tokens
                    else None,
                    refresh_token=vault.encrypt("leaked-refresh-token")
                    if tokens
                    else None,
                    expires_at=first_run + timedelta(minutes=10) if tokens else None,
                    updated_at=first_run - timedelta(hours=8),
                )
            )
    before = stored_rows(session_factory)
    url = f"{AUTHORITY}/token"
    if answer is not None:
        offline_fpl.answer(url, answer, method="POST")

    with running_five_minute_jobs(app) as run:
        # Only what the runs log: a start with an unusable key has its own say.
        seen = len(logs())
        for run_number, expected_sends in enumerate(sends):
            now = first_run + run_number * FIVE_MINUTES
            run()

            assert (
                sum(str(request.url) == url for request in offline_fpl.requests)
                == expected_sends
            )
            records, seen = logs()[seen:], len(logs())
            levels = {record["level"] for record in records}
            assert levels & {"warning", "error", "critical"} == (
                {"warning"} if failure else set()
            )
            warnings = [record for record in records if record["level"] == "warning"]
            for warning in warnings:
                assert warning["event"] == "sign-in refresh failed"
                # Which failure it was, wherever the record puts it.
                assert failure in str(warning)

    assert "leaked-" not in str(logs())
    if lapses:
        with session_factory() as session:
            credential = session.get_one(FplCredential, 1)
        assert credential.lapsed_at == first_run
        assert credential.updated_at == first_run
    else:
        assert stored_rows(session_factory) == before
