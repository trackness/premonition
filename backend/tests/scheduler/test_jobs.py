from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from queue import Queue

import httpx2
import pytest
from apscheduler.events import (
    EVENT_JOB_ERROR,
    EVENT_JOB_EXECUTED,
    EVENT_JOB_SUBMITTED,
)
from apscheduler.job import Job
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.auth.models import FplCredential, VaultKey
from app.auth.vault import Vault, key_fingerprint
from app.fpl.models import Fixture, Gameweek, Player
from app.scheduler.jobs import get_clock
from app.scheduler.lifespan import get_scheduler
from app.settings import get_settings
from app.sync.models import CollectorSnapshot, CollectorStatus

FPL_API = "https://fantasy.premierleague.com/api/"


def test_public_fpl_data_is_collected_from_a_minute_after_the_start_and_after_30_minutes(
    app, session_factory, offline_fpl, fpl
):
    # Days from any deadline in the recorded gameweeks.
    collected_at = datetime(2026, 9, 1, 12, tzinfo=UTC)
    now = collected_at
    app.dependency_overrides[get_clock] = lambda: lambda: now

    schedulers: list[AsyncIOScheduler] = []
    submitted = []
    finished = Queue()

    def kept_scheduler() -> AsyncIOScheduler:
        scheduler = get_scheduler()
        scheduler.add_listener(submitted.append, EVENT_JOB_SUBMITTED)
        scheduler.add_listener(finished.put, EVENT_JOB_EXECUTED | EVENT_JOB_ERROR)
        schedulers.append(scheduler)
        return scheduler

    app.dependency_overrides[get_scheduler] = kept_scheduler

    # A row that has never been fetched is as due as a missing one.
    with session_factory.begin() as session:
        session.add(
            CollectorSnapshot(
                name="fixtures",
                fetched_at=None,
                expires_at=None,
                status=CollectorStatus.FAILED,
                detail="refused",
            )
        )

    requests_seen = 0

    def newly_requested() -> list[str]:
        nonlocal requests_seen
        new = offline_fpl.requests[requests_seen:]
        requests_seen += len(new)
        paths = [str(request.url).removeprefix(FPL_API) for request in new]
        return [p for p in paths if p in ("bootstrap-static/", "fixtures/")]

    before = datetime.now(UTC)
    with TestClient(app):
        after = datetime.now(UTC)
        (scheduler,) = schedulers
        jobs = scheduler.get_jobs()
        minute = timedelta(minutes=1)
        # Nothing runs at the start: the first run is a minute later.
        assert submitted == []
        assert all(job.next_run_time >= before + minute for job in jobs)
        due = [job for job in jobs if job.next_run_time <= after + minute]
        assert due
        for job in due:
            first = job.next_run_time
            second = job.trigger.get_next_fire_time(first, first)
            third = job.trigger.get_next_fire_time(second, second)
            assert second - first <= minute
            assert third - second == minute

        def check_at(time: datetime) -> list[str]:
            """Run the jobs due every minute as though it were `time`."""
            nonlocal now
            now = time
            for job in due:
                job.modify(next_run_time=datetime.now(UTC))
                assert finished.get(timeout=10).exception is None
            return newly_requested()

        assert check_at(collected_at) == ["bootstrap-static/", "fixtures/"]

        bootstrap = fpl("bootstrap-static")
        with session_factory() as session:
            assert set(session.scalars(select(Gameweek.id))) == {
                event["id"] for event in bootstrap["events"]
            }
            assert {
                player.id: (player.now_cost, player.news)
                for player in session.scalars(select(Player))
            } == {
                element["id"]: (element["now_cost"], element["news"])
                for element in bootstrap["elements"]
            }
            assert set(session.scalars(select(Fixture.id))) == {
                fixture["id"] for fixture in fpl("fixtures")
            }

        # Each collection has its own age: the fixtures are now 10 minutes younger.
        with session_factory.begin() as session:
            session.get_one(CollectorSnapshot, "fixtures").fetched_at = (
                collected_at + timedelta(minutes=10)
            )
        ttl = timedelta(minutes=30)
        moment = timedelta(microseconds=1)
        assert check_at(collected_at + ttl) == []
        assert check_at(collected_at + ttl + moment) == ["bootstrap-static/"]
        assert check_at(collected_at + timedelta(minutes=10) + ttl) == []
        assert check_at(collected_at + timedelta(minutes=10) + ttl + moment) == [
            "fixtures/"
        ]


@contextmanager
def running(app: FastAPI) -> Generator[Callable[[], None]]:
    """The started application, as a function that runs the jobs due every minute."""
    schedulers: list[AsyncIOScheduler] = []
    finished = Queue()

    def kept_scheduler() -> AsyncIOScheduler:
        scheduler = get_scheduler()
        scheduler.add_listener(finished.put, EVENT_JOB_EXECUTED | EVENT_JOB_ERROR)
        schedulers.append(scheduler)
        return scheduler

    app.dependency_overrides[get_scheduler] = kept_scheduler
    with TestClient(app):
        soon = datetime.now(UTC) + timedelta(minutes=1)
        (scheduler,) = schedulers
        due = [job for job in scheduler.get_jobs() if job.next_run_time <= soon]
        assert due

        def run() -> None:
            for job in due:
                job.modify(next_run_time=datetime.now(UTC))
                assert finished.get(timeout=10).exception is None

        yield run


def test_without_an_override_each_run_judges_the_age_of_the_data_by_the_present_time(
    app, session_factory, offline_fpl
):
    def fetched_ago(name: str, age: timedelta) -> None:
        with session_factory.begin() as session:
            session.merge(
                CollectorSnapshot(
                    name=name,
                    fetched_at=datetime.now(UTC) - age,
                    status=CollectorStatus.OK,
                )
            )

    paths = {
        "bootstrap-static": "bootstrap-static/",
        "fixtures": "fixtures/",
        "set-piece-notes": "team/set-piece-notes/",
    }

    # Each well clear of its TTL, so that a slow machine changes nothing.
    fetched_ago("fixtures", timedelta(minutes=29))
    with running(app) as run:
        # Twice, so that a time kept from the start or from an earlier run shows.
        for _ in range(2):
            fetched_ago("bootstrap-static", timedelta(minutes=31))
            fetched_ago("set-piece-notes", timedelta(hours=25))
            offline_fpl.requests.clear()
            before = datetime.now(UTC)
            run()
            after = datetime.now(UTC)

            requested = [
                str(request.url).removeprefix(FPL_API)
                for request in offline_fpl.requests
            ]
            assert sorted(path for path in requested if path in paths.values()) == [
                paths["bootstrap-static"],
                paths["set-piece-notes"],
            ]
            with session_factory() as session:
                for name in ("bootstrap-static", "set-piece-notes"):
                    snapshot = session.get_one(CollectorSnapshot, name)
                    assert before <= snapshot.fetched_at <= after


FIVE_MINUTES = timedelta(minutes=5)
KEY = "k" * 32
AUTHORITY = "https://account.premierleague.com/as"


@pytest.fixture
def master_key(monkeypatch):
    """The app starts under `KEY`: request this before `app`."""
    monkeypatch.setenv("PREMONITION_MASTER_KEY", KEY)


@contextmanager
def running_five_minute_jobs(app: FastAPI) -> Generator[Callable[[], None]]:
    """The started application, as a function that runs the jobs due every 5 minutes."""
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
    with TestClient(app):
        after = datetime.now(UTC)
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


def test_a_sign_in_that_comes_due_is_refreshed_by_a_job_every_five_minutes(
    master_key, app, session_factory, offline_fpl
):
    expiry = datetime(2027, 3, 13, 15, 0, tzinfo=UTC)
    now = expiry - timedelta(minutes=10, seconds=1)
    app.dependency_overrides[get_clock] = lambda: lambda: now
    vault = Vault.from_secrets([KEY])
    with session_factory.begin() as session:
        session.add(
            FplCredential(
                id=1,
                oidc_authority=AUTHORITY,
                oidc_client_id="made-up-client",
                access_token=vault.encrypt("made-up-access-token"),
                refresh_token=vault.encrypt("made-up-refresh-token"),
                expires_at=expiry,
                updated_at=expiry - timedelta(hours=8),
            )
        )
    url = f"{AUTHORITY}/token"
    offline_fpl.answer(
        url,
        httpx2.Response(
            200,
            json={
                "access_token": "made-up-next-access-token",
                "token_type": "Bearer",
                "expires_in": 28800,
                "refresh_token": "made-up-next-refresh-token",
            },
        ),
        method="POST",
    )

    def token_requests() -> int:
        return sum(str(request.url) == url for request in offline_fpl.requests)

    with running_five_minute_jobs(app) as run:
        run()
        assert token_requests() == 0

        # Each run judges by its own time: the token is now due.
        now = expiry - timedelta(minutes=10)
        run()
        assert token_requests() == 1

    with session_factory() as session:
        credential = session.get_one(FplCredential, 1)
    assert vault.decrypt(credential.access_token) == "made-up-next-access-token"
    assert vault.decrypt(credential.refresh_token) == "made-up-next-refresh-token"
    assert credential.expires_at == now + timedelta(seconds=28800)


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
