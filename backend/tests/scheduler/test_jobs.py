from datetime import UTC, datetime, timedelta
from queue import Queue

from apscheduler.events import (
    EVENT_JOB_ERROR,
    EVENT_JOB_EXECUTED,
    EVENT_JOB_SUBMITTED,
)
from apscheduler.schedulers.asyncio import AsyncIOScheduler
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
