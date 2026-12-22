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
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.fpl.models import Fixture, Gameweek, Player
from app.scheduler.jobs import get_clock
from app.scheduler.lifespan import get_scheduler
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
def running(app: FastAPI) -> Generator[Callable[..., None]]:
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

        def run(*, may_raise: bool = False) -> None:
            for job in due:
                job.modify(next_run_time=datetime.now(UTC))
                event = finished.get(timeout=10)
                assert may_raise or event.exception is None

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

    # A minute either side of the TTL, so that a slow machine changes nothing.
    fetched_ago("fixtures", timedelta(minutes=29))
    with running(app) as run:
        # Twice, so that a time kept from the start or from an earlier run shows.
        for _ in range(2):
            fetched_ago("bootstrap-static", timedelta(minutes=31))
            offline_fpl.requests.clear()
            before = datetime.now(UTC)
            run()
            after = datetime.now(UTC)

            assert [str(request.url) for request in offline_fpl.requests] == [
                FPL_API + "bootstrap-static/"
            ]
            with session_factory() as session:
                snapshot = session.get_one(CollectorSnapshot, "bootstrap-static")
                assert before <= snapshot.fetched_at <= after


def test_a_sync_clears_the_earlier_failure_and_says_when_the_data_expires(
    app, session_factory
):
    synced_at = datetime(2026, 9, 1, 12, tzinfo=UTC)
    app.dependency_overrides[get_clock] = lambda: lambda: synced_at
    with session_factory.begin() as session:
        for name in ("bootstrap-static", "fixtures"):
            session.add(
                CollectorSnapshot(
                    name=name,
                    fetched_at=synced_at - timedelta(hours=1),
                    expires_at=synced_at - timedelta(minutes=30),
                    status=CollectorStatus.FAILED,
                    detail="refused",
                )
            )

    with running(app) as run:
        run()

    with TestClient(app) as client:
        listed = {
            row["name"]: (row["status"], row["detail"], row["expires_at"])
            for row in client.get("/api/sync/collectors").json()
        }
    synced = ("ok", None, "2026-09-01T12:30:00Z")
    assert listed["bootstrap-static"] == synced
    assert listed["fixtures"] == synced


@pytest.mark.parametrize("collection", ["bootstrap-static", "fixtures"])
@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(
            httpx2.ConnectError("[Errno 111] Connection refused"), id="network-error"
        ),
        pytest.param(httpx2.Response(500), id="server-error"),
        # The client hands back a 4xx without raising.
        pytest.param(
            httpx2.Response(404, json={"detail": "Not found."}), id="not-found"
        ),
        pytest.param(
            httpx2.Response(503, json="The game is being updated."), id="updating-503"
        ),
        pytest.param(
            httpx2.Response(200, html="<html>The game is being updated.</html>"),
            id="updating-page",
        ),
    ],
)
def test_a_failed_fetch_is_recorded_keeps_what_is_stored_and_is_tried_again(
    app, session_factory, offline_fpl, fpl, collection, failure
):
    collected_at = datetime(2026, 9, 1, 12, tzinfo=UTC)
    later = collected_at + timedelta(minutes=31)
    now = collected_at
    app.dependency_overrides[get_clock] = lambda: lambda: now
    url = f"{FPL_API}{collection}/"

    def fpl_fails() -> None:
        offline_fpl.answer(url, failure)

    def fpl_recovers() -> None:
        offline_fpl.answer(url, httpx2.Response(200, json=fpl(collection)))

    def row() -> tuple[str, datetime | None] | None:
        with session_factory() as session:
            found = session.get(CollectorSnapshot, collection)
            return found and (found.status, found.fetched_at)

    def assert_detail_says_nothing_of_the_url() -> None:
        with session_factory() as session:
            detail = session.get_one(CollectorSnapshot, collection).detail
        assert detail
        assert "://" not in detail
        assert "fantasy.premierleague.com" not in detail

    def stored() -> tuple[set[int], set[int], set[int]]:
        with session_factory() as session:
            return (
                set(session.scalars(select(Gameweek.id))),
                set(session.scalars(select(Player.id))),
                set(session.scalars(select(Fixture.id))),
            )

    fpl_fails()
    with running(app) as run:
        # Nothing has ever been fetched.
        run(may_raise=True)
        assert row() == ("failed", None)
        assert_detail_says_nothing_of_the_url()

        fpl_recovers()
        run()
        assert row() == ("ok", collected_at)
        collected = stored()
        assert all(collected)

        fpl_fails()
        now = later
        run(may_raise=True)
        assert row() == ("failed", collected_at)
        assert_detail_says_nothing_of_the_url()
        assert stored() == collected

        fpl_recovers()
        run()
        assert row() == ("ok", later)


def test_a_failed_bootstrap_static_holds_back_due_fixtures_only_while_no_clubs_are_stored(
    app, session_factory, offline_fpl, fpl
):
    collected_at = datetime(2026, 9, 1, 12, tzinfo=UTC)
    later = collected_at + timedelta(minutes=31)
    now = collected_at
    app.dependency_overrides[get_clock] = lambda: lambda: now
    url = FPL_API + "bootstrap-static/"

    def fpl_fails() -> None:
        offline_fpl.answer(url, httpx2.ConnectError("[Errno 111] Connection refused"))

    def fpl_recovers() -> None:
        offline_fpl.answer(url, httpx2.Response(200, json=fpl("bootstrap-static")))

    def fetched() -> dict[str, datetime]:
        with session_factory() as session:
            return {
                row.name: row.fetched_at
                for row in session.scalars(select(CollectorSnapshot))
                if row.fetched_at
            }

    def stored_fixtures() -> set[int]:
        with session_factory() as session:
            return set(session.scalars(select(Fixture.id)))

    every_fixture = {fixture["id"] for fixture in fpl("fixtures")}
    fpl_fails()
    with running(app) as run:
        # No clubs for the fixtures to refer to.
        run(may_raise=True)
        assert fetched() == {}
        assert stored_fixtures() == set()
        with session_factory() as session:
            snapshot = session.get_one(CollectorSnapshot, "bootstrap-static")
            assert snapshot.detail == "The data could not be collected from FPL."

        fpl_recovers()
        run()
        assert fetched() == {"bootstrap-static": collected_at, "fixtures": collected_at}
        assert stored_fixtures() == every_fixture

        fpl_fails()
        now = later
        run(may_raise=True)
        assert fetched() == {"bootstrap-static": collected_at, "fixtures": later}


def test_each_failed_collection_is_logged_as_an_error_with_its_traceback(
    app, session_factory, offline_fpl, logs
):
    collected_at = datetime(2026, 9, 1, 12, tzinfo=UTC)
    now = collected_at
    app.dependency_overrides[get_clock] = lambda: lambda: now

    with running(app) as run:
        run()
        # A different error for each, to tell the two tracebacks apart.
        offline_fpl.answer(
            FPL_API + "bootstrap-static/",
            httpx2.ConnectError("[Errno 111] Connection refused"),
        )
        offline_fpl.answer(FPL_API + "fixtures/", httpx2.Response(500))
        now = collected_at + timedelta(minutes=31)
        run(may_raise=True)

    errors = [
        record
        for record in logs()
        if record["level"] == "error"
        and record["logger"] == "app.sync.runner"
        and record.get("event") == "collection failed"
    ]
    for collection, error in (
        ("bootstrap-static", "httpx2.ConnectError"),
        ("fixtures", "httpx2.HTTPStatusError"),
    ):
        tracebacks = [
            record.get("exception", "")
            for record in errors
            # Named by the record itself, not only by the URL in its traceback.
            if any(
                collection in str(value)
                for key, value in record.items()
                if key != "exception"
            )
        ]
        assert any(
            traceback.startswith("Traceback") and error in traceback
            for traceback in tracebacks
        ), collection
