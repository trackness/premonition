from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from queue import Queue
from threading import Event

import httpx2
import pytest
from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_EXECUTED
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, text

from app.auth.models import FplCredential
from app.fpl.freshness import current_time, get_clock
from app.fpl.models import Fixture, Gameweek, Player, PlayerPoints, SetPieceNote
from app.leagues.models import League, LeagueType, Rival
from app.leagues.selection import choose_league
from app.scheduler.lifespan import get_scheduler
from app.sync.models import CollectorSnapshot, CollectorStatus

FPL_API = "https://fantasy.premierleague.com/api/"


@contextmanager
def running(
    app: FastAPI,
    finished: Queue | None = None,
    clients: list[TestClient] | None = None,
) -> Generator[Callable[..., None]]:
    """The started application, as a function that runs the jobs due every minute.

    Given a time `at`, it runs instead the jobs whose schedules fire exactly then.
    Given an event `until`, it returns once that is set and leaves the job running:
    the end of the run then arrives in `finished`. The application's client is added
    to `clients`.
    """
    schedulers: list[AsyncIOScheduler] = []
    if finished is None:
        finished = Queue()

    def kept_scheduler() -> AsyncIOScheduler:
        scheduler = get_scheduler()
        scheduler.add_listener(finished.put, EVENT_JOB_EXECUTED | EVENT_JOB_ERROR)
        schedulers.append(scheduler)
        return scheduler

    app.dependency_overrides[get_scheduler] = kept_scheduler
    with TestClient(app) as client:
        if clients is not None:
            clients.append(client)
        (scheduler,) = schedulers
        jobs = scheduler.get_jobs()
        # Chosen by how often they run, so that the time of day changes nothing.
        due = []
        for job in jobs:
            first = job.next_run_time
            following = job.trigger.get_next_fire_time(first, first)
            if following - first <= timedelta(minutes=1):
                due.append(job)
            else:
                job.pause()
        assert due

        def run(
            *,
            at: datetime | None = None,
            may_raise: bool = False,
            until: Event | None = None,
        ) -> None:
            chosen = due
            if at is not None:
                chosen = [
                    job
                    for job in jobs
                    if job.trigger.get_next_fire_time(None, at) == at
                ]
            for job in chosen:
                job.modify(next_run_time=datetime.now(UTC))
                if until is None:
                    event = finished.get(timeout=10)
                    assert may_raise or event.exception is None
                else:
                    assert until.wait(timeout=10)
                if job not in due:
                    job.pause()

        yield run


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
    ("failure", "recorded", "wait"),
    [
        pytest.param(
            httpx2.ConnectError("[Errno 111] Connection refused"),
            "failed",
            timedelta(),
            id="network-error",
        ),
        pytest.param(httpx2.Response(500), "failed", timedelta(), id="server-error"),
        # The client hands back a 4xx without raising.
        pytest.param(
            httpx2.Response(404, json={"detail": "Not found."}),
            "failed",
            timedelta(),
            id="not-found",
        ),
        # FPL updating the game pauses the sync for a time.
        pytest.param(
            httpx2.Response(503, json="The game is being updated."),
            "paused",
            timedelta(minutes=5),
            id="updating-503",
        ),
        pytest.param(
            httpx2.Response(200, html="<html>The game is being updated.</html>"),
            "paused",
            timedelta(minutes=5),
            id="updating-page",
        ),
    ],
)
def test_a_failed_fetch_is_recorded_keeps_what_is_stored_and_is_tried_again(
    app, session_factory, offline_fpl, fpl, collection, failure, recorded, wait
):
    collected_at = datetime(2026, 9, 1, 12, tzinfo=UTC)
    resumed_at = collected_at + wait
    later = resumed_at + timedelta(minutes=31)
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
        assert row() == (recorded, None)
        assert_detail_says_nothing_of_the_url()

        fpl_recovers()
        now = resumed_at
        run()
        assert row() == ("ok", resumed_at)
        collected = stored()
        assert all(collected)

        fpl_fails()
        now = later
        run(may_raise=True)
        assert row() == (recorded, resumed_at)
        assert_detail_says_nothing_of_the_url()
        assert stored() == collected

        fpl_recovers()
        now = later + wait
        run()
        assert row() == ("ok", later + wait)


def test_a_failed_bootstrap_static_lets_due_fixtures_be_stored_only_when_clubs_are_stored(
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
        names = ("bootstrap-static", "fixtures", "set-piece-notes")
        with session_factory() as session:
            return {
                row.name: row.fetched_at
                for row in session.scalars(select(CollectorSnapshot))
                if row.name in names and row.fetched_at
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
        assert fetched() == {
            "bootstrap-static": collected_at,
            "fixtures": collected_at,
            "set-piece-notes": collected_at,
        }
        assert stored_fixtures() == every_fixture

        fpl_fails()
        now = later
        run(may_raise=True)
        assert fetched() == {
            "bootstrap-static": collected_at,
            "fixtures": later,
            "set-piece-notes": collected_at,
        }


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


def test_set_piece_notes_are_collected_once_they_are_24_hours_old(
    app, session_factory, offline_fpl, fpl
):
    day = timedelta(hours=24)
    # A day later it is one hour before a recorded deadline, where other data ages faster.
    collected_at = datetime(2026, 9, 4, 17, 30, tzinfo=UTC) - timedelta(hours=1) - day
    now = collected_at
    app.dependency_overrides[get_clock] = lambda: lambda: now
    # A row that has never been fetched is as due as a missing one.
    with session_factory.begin() as session:
        session.add(
            CollectorSnapshot(
                name="set-piece-notes",
                fetched_at=None,
                expires_at=None,
                status=CollectorStatus.FAILED,
                detail="refused",
            )
        )

    paths = ("bootstrap-static/", "fixtures/", "team/set-piece-notes/")

    def requested_at(time: datetime, run: Callable[..., None]) -> list[str]:
        nonlocal now
        now = time
        offline_fpl.requests.clear()
        run()
        requested = [
            str(request.url).removeprefix(FPL_API) for request in offline_fpl.requests
        ]
        return sorted(path for path in requested if path in paths)

    def notes_row() -> tuple[str, datetime | None, datetime | None, str | None]:
        with session_factory() as session:
            row = session.get_one(CollectorSnapshot, "set-piece-notes")
            return row.status, row.fetched_at, row.expires_at, row.detail

    with running(app) as run:
        # The notes refer to clubs, which this run has to store first.
        requested_at(collected_at, run)
        assert notes_row() == ("ok", collected_at, collected_at + day, None)
        with session_factory() as session:
            assert set(
                session.execute(
                    select(SetPieceNote.team_id, SetPieceNote.info_message)
                ).tuples()
            ) == {
                (team["id"], note["info_message"])
                for team in fpl("set-piece-notes")["teams"]
                for note in team["notes"]
            }

        assert requested_at(collected_at + day, run) == [
            "bootstrap-static/",
            "fixtures/",
        ]

        later = collected_at + day + timedelta(microseconds=1)
        assert requested_at(later, run) == ["team/set-piece-notes/"]
        assert notes_row() == ("ok", later, later + day, None)


def test_from_2_hours_before_a_deadline_until_it_data_is_collected_once_5_minutes_old(
    app, session_factory, offline_fpl, fpl
):
    # Of gameweek 18, while FPL's flags still name 17 as the next one.
    deadline = datetime(2026, 12, 29, 18, tzinfo=UTC)
    opens = deadline - timedelta(hours=2)
    ttl = timedelta(minutes=5)
    usual_ttl = timedelta(minutes=30)
    moment = timedelta(microseconds=1)
    now = opens - ttl - timedelta(minutes=1)
    app.dependency_overrides[get_clock] = lambda: lambda: now

    # By then the matches of gameweek 17 are over, and its points keep for 30 minutes.
    fixtures = fpl("fixtures")
    for fixture in fixtures:
        if fixture["event"] == 17:
            fixture.update(started=True, finished_provisional=True, finished=True)
    offline_fpl.answer(FPL_API + "fixtures/", httpx2.Response(200, json=fixtures))
    offline_fpl.answer(
        FPL_API + "event/17/live/", httpx2.Response(200, json=fpl("event-16-live"))
    )

    paths = (
        "bootstrap-static/",
        "fixtures/",
        "team/set-piece-notes/",
        "event/17/live/",
    )
    both = ["bootstrap-static/", "fixtures/"]

    def requested_at(time: datetime, run: Callable[..., None]) -> list[str]:
        nonlocal now
        now = time
        offline_fpl.requests.clear()
        run()
        requested = [
            str(request.url).removeprefix(FPL_API) for request in offline_fpl.requests
        ]
        return sorted(path for path in requested if path in paths)

    def rows() -> list[tuple[datetime | None, datetime | None]]:
        with session_factory() as session:
            return [
                (row.fetched_at, row.expires_at)
                for name in ("bootstrap-static", "fixtures")
                for row in [session.get_one(CollectorSnapshot, name)]
            ]

    with running(app) as run:
        run()
        assert requested_at(opens - moment, run) == []
        assert requested_at(opens, run) == both
        assert rows() == [(opens, opens + ttl)] * 2
        assert requested_at(opens + ttl, run) == []
        assert requested_at(opens + ttl + moment, run) == both

        requested_at(deadline - ttl - moment, run)
        assert requested_at(deadline, run) == both
        assert rows() == [(deadline, deadline + ttl)] * 2

        assert requested_at(deadline + ttl + moment, run) == []
        assert requested_at(deadline + usual_ttl, run) == []
        later = deadline + usual_ttl + moment
        assert requested_at(later, run) == both
        assert rows() == [(later, later + usual_ttl)] * 2


def test_from_2_hours_before_a_deadline_until_it_the_entrys_data_is_5_minutes_fresh(
    app, session_factory, offline_fpl, fpl
):
    # Of gameweek 18, while FPL's flags still name 17 as the next one.
    deadline = datetime(2026, 12, 29, 18, tzinfo=UTC)
    opens = deadline - timedelta(hours=2)
    ttl = timedelta(minutes=5)
    usual_ttl = timedelta(hours=1)
    moment = timedelta(microseconds=1)
    first = opens - ttl - timedelta(minutes=1)
    now = first
    app.dependency_overrides[get_clock] = lambda: lambda: now

    standings = fpl("leagues-classic-80000001-standings")["standings"]["results"]
    for rival in [*(result["entry"] for result in standings), 90_000_001]:
        offline_fpl.answer(
            f"{FPL_API}entry/{rival}/history/",
            httpx2.Response(200, json=fpl("entry-90000001-history")),
        )
    # The team is that of the current gameweek: 17, and 18 from its deadline.
    for gameweek in (17, 18):
        offline_fpl.answer(
            f"{FPL_API}entry/90000001/event/{gameweek}/picks/",
            httpx2.Response(200, json=fpl("entry-90000001-event-16-picks")),
        )
        offline_fpl.answer(
            f"{FPL_API}event/{gameweek}/live/",
            httpx2.Response(200, json=fpl("event-16-live")),
        )

    with session_factory.begin() as session:
        session.add(FplCredential(id=1, entry_id=90_000_001, updated_at=first))
        session.add(
            League(
                id=80_000_001,
                name="Made-up League",
                league_type=LeagueType.CLASSIC,
                selected=True,
                member_count=10,
                entry_rank=1,
            )
        )

    names = ("entry-leagues", "my-team", "league-standings", "rival-chips")

    def rows_after_a_check(
        time: datetime, run: Callable[..., None]
    ) -> dict[str, tuple[str, datetime | None, datetime | None]]:
        nonlocal now
        now = time
        run()
        with session_factory() as session:
            return {
                row.name: (row.status, row.fetched_at, row.expires_at)
                for row in session.scalars(select(CollectorSnapshot))
                if row.name in names
            }

    def collected(
        time: datetime, limit: timedelta
    ) -> dict[str, tuple[str, datetime, datetime]]:
        return dict.fromkeys(names, ("ok", time, time + limit))

    with running(app) as run:
        assert rows_after_a_check(first, run) == collected(first, usual_ttl)
        before = opens - moment
        assert rows_after_a_check(before, run) == collected(first, usual_ttl)
        assert rows_after_a_check(opens, run) == collected(opens, ttl)
        assert rows_after_a_check(opens + ttl, run) == collected(opens, ttl)
        again = opens + ttl + moment
        assert rows_after_a_check(again, run) == collected(again, ttl)

        rows_after_a_check(deadline - ttl - moment, run)
        assert rows_after_a_check(deadline, run) == collected(deadline, ttl)

        after = deadline + ttl + moment
        assert rows_after_a_check(after, run) == collected(deadline, ttl)
        an_hour_on = deadline + usual_ttl
        assert rows_after_a_check(an_hour_on, run) == collected(deadline, ttl)
        later = an_hour_on + moment
        assert rows_after_a_check(later, run) == collected(later, usual_ttl)


@pytest.mark.parametrize(
    ("gameweek_id", "moved_by", "lockdown", "checked"),
    [
        # 09:01 UK on the morning after the gameweek's last match.
        pytest.param(
            16,
            timedelta(),
            datetime(2026, 12, 22, 9, 1, tzinfo=UTC),
            False,
            id="winter",
        ),
        # The recorded matches of gameweek 16, played as those of gameweek 3.
        pytest.param(
            3,
            timedelta(days=-105),
            datetime(2026, 9, 8, 8, 1, tzinfo=UTC),
            False,
            id="summer",
        ),
        # FPL has checked the gameweek's data by then: its points are final.
        pytest.param(
            16,
            timedelta(),
            datetime(2026, 12, 22, 9, 1, tzinfo=UTC),
            True,
            id="final-points",
        ),
    ],
)
def test_on_the_morning_after_a_gameweeks_last_match_everything_is_collected(
    app, session_factory, offline_fpl, fpl, gameweek_id, moved_by, lockdown, checked
):
    day = timedelta(days=1)
    now = lockdown
    app.dependency_overrides[get_clock] = lambda: lambda: now

    bootstrap = fpl("bootstrap-static")

    def fpl_has_checked_the_gameweek(done: bool) -> None:
        for event in bootstrap["events"]:
            if event["id"] == gameweek_id:
                event.update(finished=done, data_checked=done)
        offline_fpl.answer(
            FPL_API + "bootstrap-static/", httpx2.Response(200, json=bootstrap)
        )

    fpl_has_checked_the_gameweek(False)
    live_path = f"event/{gameweek_id}/live/"
    offline_fpl.answer(
        FPL_API + live_path, httpx2.Response(200, json=fpl("event-16-live"))
    )

    fixtures = fpl("fixtures")
    matches = [fixture for fixture in fixtures if fixture["event"] == 16]
    for match in matches:
        kickoff = datetime.fromisoformat(match["kickoff_time"]) + moved_by
        match.update(event=gameweek_id, kickoff_time=kickoff.isoformat())
    last_match = max(matches, key=lambda match: match["kickoff_time"])
    # One match of the gameweek is postponed, with no new date yet.
    postponed = next(match for match in matches if match is not last_match)
    postponed.update(
        kickoff_time=None, started=None, finished=False, finished_provisional=False
    )

    def fpl_has_the_last_match(*, over: bool) -> None:
        last_match.update(started=over, finished_provisional=over)
        offline_fpl.answer(FPL_API + "fixtures/", httpx2.Response(200, json=fixtures))

    paths = ("bootstrap-static/", "fixtures/", "team/set-piece-notes/", live_path)

    def requested_at(
        time: datetime, run: Callable[..., None], *, at: datetime | None = None
    ) -> list[str]:
        nonlocal now
        now = time
        offline_fpl.requests.clear()
        run(at=at)
        requested = [
            str(request.url).removeprefix(FPL_API) for request in offline_fpl.requests
        ]
        return sorted(path for path in requested if path in paths)

    fpl_has_the_last_match(over=False)
    with running(app) as run:
        # Nothing is stored yet, so there is no match to follow.
        assert requested_at(lockdown, run, at=lockdown) == []

        # Between two match days. The check of every minute collects what is due,
        # which leaves nothing old.
        between = lockdown - day
        requested_at(between, run)
        assert requested_at(between, run, at=between) == []

        fpl_has_the_last_match(over=True)
        fpl_has_checked_the_gameweek(checked)
        requested_at(lockdown, run)
        # On that day it happens at 09:01 UK, and at no other time.
        midnight = lockdown - timedelta(hours=9, minutes=1)
        collected = {}
        for minute in range(24 * 60):
            time = midnight + timedelta(minutes=minute)
            if requested := requested_at(time, run, at=time):
                collected[time] = requested
        assert collected == {lockdown: sorted(paths)}
        with session_factory() as session:
            points = session.get_one(CollectorSnapshot, "live-points")
        expires_at = None if checked else lockdown + timedelta(minutes=30)
        assert (points.fetched_at, points.expires_at) == (lockdown, expires_at)

        following = lockdown + day
        requested_at(following, run)
        assert requested_at(following, run, at=following) == []


@pytest.mark.parametrize(
    "answered_in_the_full_sync",
    [True, False],
    ids=["during-the-09:01-sync", "during-the-check-before-it"],
)
def test_fpl_updating_the_game_pauses_the_sync_for_5_minutes_and_then_it_resumes(
    app, session_factory, offline_fpl, fpl, logs, answered_in_the_full_sync
):
    # 09:01 UK on the morning after gameweek 16, which FPL has checked: its points
    # are final.
    lockdown = datetime(2026, 12, 22, 9, 1, tzinfo=UTC)
    updating_at = lockdown
    if not answered_in_the_full_sync:
        updating_at -= timedelta(minutes=1)
    # FPL takes a while to answer.
    answered_at = updating_at + timedelta(seconds=40)
    pause_ends = answered_at + timedelta(minutes=5)
    now = lockdown - timedelta(minutes=2)
    updating = False

    def clock() -> datetime:
        if updating and any(
            str(request.url) == FPL_API + "fixtures/"
            for request in offline_fpl.requests
        ):
            return max(now, answered_at)
        return now

    app.dependency_overrides[get_clock] = lambda: clock

    bootstrap = fpl("bootstrap-static")
    for event in bootstrap["events"]:
        if event["id"] == 16:
            event.update(finished=True, data_checked=True)
    fixtures = fpl("fixtures")
    for fixture in fixtures:
        if fixture["event"] == 16:
            fixture.update(started=True, finished_provisional=True)
    offline_fpl.answer(
        FPL_API + "bootstrap-static/", httpx2.Response(200, json=bootstrap)
    )

    def fpl_has_fixtures() -> None:
        offline_fpl.answer(FPL_API + "fixtures/", httpx2.Response(200, json=fixtures))

    paths = (
        "bootstrap-static/",
        "fixtures/",
        "team/set-piece-notes/",
        "event/16/live/",
    )
    names = ("bootstrap-static", "fixtures", "set-piece-notes", "live-points")
    not_collected = ("fixtures", "set-piece-notes", "live-points")

    def requested_at(
        time: datetime, run: Callable[..., None], *, at: datetime | None = None
    ) -> list[str]:
        nonlocal now
        now = time
        offline_fpl.requests.clear()
        run(at=at, may_raise=True)
        return [
            str(request.url).removeprefix(FPL_API) for request in offline_fpl.requests
        ]

    def rows() -> dict[str, tuple[str, datetime | None]]:
        with session_factory() as session:
            return {
                row.name: (row.status, row.fetched_at)
                for row in session.scalars(select(CollectorSnapshot))
                if row.name in names
            }

    fpl_has_fixtures()
    with running(app) as run:
        collected_at = now
        requested_at(collected_at, run)
        assert rows() == dict.fromkeys(names, ("ok", collected_at))

        offline_fpl.answer(
            FPL_API + "fixtures/",
            httpx2.Response(503, json="The game is being updated."),
        )
        if answered_in_the_full_sync:
            updating = True
            requested = requested_at(lockdown, run, at=lockdown)
            updating = False
            # The run ends with the answer.
            assert [path for path in requested if path in paths] == [
                "bootstrap-static/",
                "fixtures/",
            ]
            paused = dict.fromkeys(not_collected, ("paused", collected_at))
            assert rows() == {"bootstrap-static": ("ok", lockdown), **paused}
            fpl_has_fixtures()
        else:
            # Only the fixtures are due at this check.
            fixtures_at = updating_at - timedelta(minutes=31)
            with session_factory.begin() as session:
                session.get_one(CollectorSnapshot, "fixtures").fetched_at = fixtures_at
            updating = True
            requested = requested_at(updating_at, run)
            updating = False
            assert [path for path in requested if path in paths] == ["fixtures/"]
            # What was not due stays as it was.
            assert rows() == {
                **dict.fromkeys(names, ("ok", collected_at)),
                "fixtures": ("paused", fixtures_at),
            }
            fpl_has_fixtures()
            # The full sync falls into the pause.
            assert requested_at(lockdown, run, at=lockdown) == []
            paused = {
                **dict.fromkeys(names, ("paused", collected_at)),
                "fixtures": ("paused", fixtures_at),
            }
            assert rows() == paused
        with session_factory() as session:
            for name in paused:
                detail = session.get_one(CollectorSnapshot, name).detail
                assert detail == "Syncing is paused while FPL updates the game."

        assert requested_at(pause_ends - timedelta(microseconds=1), run) == []

        # However young their data, and though the points were final.
        requested = requested_at(pause_ends, run)
        assert sorted(path for path in requested if path in paths) == sorted(
            path for name, path in zip(names, paths, strict=True) if name in paused
        )
        assert rows() == {
            "bootstrap-static": ("ok", lockdown),
            **dict.fromkeys(paused, ("ok", pause_ends)),
        }
        with session_factory() as session:
            assert session.get_one(CollectorSnapshot, "live-points").expires_at is None

    # An expected state, said once.
    (record,) = [
        record
        for record in logs()
        if record["logger"] == "app.sync.runner"
        and record["level"] in ("warning", "error")
    ]
    assert record["level"] == "warning"
    assert record["event"] == "sync paused: FPL is updating the game"
    assert "exception" not in record


def test_a_collection_that_fails_in_the_full_sync_is_tried_again_at_each_check(
    app, session_factory, offline_fpl, fpl
):
    # 09:01 UK on the morning after the last match of gameweek 16.
    lockdown = datetime(2026, 12, 22, 9, 1, tzinfo=UTC)
    minute = timedelta(minutes=1)
    now = lockdown - minute
    app.dependency_overrides[get_clock] = lambda: lambda: now
    fixtures = fpl("fixtures")
    for fixture in fixtures:
        if fixture["event"] == 16:
            fixture.update(started=True, finished_provisional=True)
    answers = {
        "fixtures/": httpx2.Response(200, json=fixtures),
        "team/set-piece-notes/": httpx2.Response(200, json=fpl("set-piece-notes")),
    }

    def fpl_answers_both(response: httpx2.Response | None = None) -> None:
        for path, recorded in answers.items():
            offline_fpl.answer(FPL_API + path, response or recorded)

    paths = ("bootstrap-static/", "event/16/live/", *answers)

    def requested_at(
        time: datetime, run: Callable[..., None], *, at: datetime | None = None
    ) -> set[str]:
        nonlocal now
        now = time
        offline_fpl.requests.clear()
        run(at=at)
        requested = {
            str(request.url).removeprefix(FPL_API) for request in offline_fpl.requests
        }
        return requested.intersection(paths)

    fpl_answers_both()
    with running(app) as run:
        # Everything is collected a minute before the full sync.
        requested_at(now, run)

        fpl_answers_both(httpx2.Response(500))
        assert requested_at(lockdown, run, at=lockdown) == set(paths)

        assert requested_at(lockdown + minute, run) == set(answers)

        fpl_answers_both()
        assert requested_at(lockdown + 2 * minute, run) == set(answers)
        with session_factory() as session:
            for name in ("fixtures", "set-piece-notes"):
                row = session.get_one(CollectorSnapshot, name)
                assert (row.status, row.fetched_at) == ("ok", lockdown + 2 * minute)

        # Once collected, they keep to their ages again.
        assert requested_at(lockdown + 3 * minute, run) == set()


@pytest.mark.parametrize(
    "failing",
    [
        pytest.param(
            {"bootstrap-static/", "team/set-piece-notes/"},
            id="gameweeks-and-set-piece-notes",
        ),
        pytest.param({"fixtures/", "event/16/live/"}, id="fixtures-and-live-points"),
    ],
)
def test_a_collection_that_failed_before_a_restart_is_tried_again_at_the_first_check(
    app, session_factory, offline_fpl, fpl, failing
):
    # 09:01 UK on the morning after the last match of gameweek 16.
    lockdown = datetime(2026, 12, 22, 9, 1, tzinfo=UTC)
    minute = timedelta(minutes=1)
    now = lockdown - minute
    app.dependency_overrides[get_clock] = lambda: lambda: now
    fixtures = fpl("fixtures")
    for fixture in fixtures:
        if fixture["event"] == 16:
            fixture.update(started=True, finished_provisional=True)
    answers = {
        "bootstrap-static/": httpx2.Response(200, json=fpl("bootstrap-static")),
        "fixtures/": httpx2.Response(200, json=fixtures),
        "team/set-piece-notes/": httpx2.Response(200, json=fpl("set-piece-notes")),
        "event/16/live/": httpx2.Response(200, json=fpl("event-16-live")),
    }
    names = {
        "bootstrap-static/": "bootstrap-static",
        "fixtures/": "fixtures",
        "team/set-piece-notes/": "set-piece-notes",
        "event/16/live/": "live-points",
    }

    def fpl_answers(failed: set[str]) -> None:
        for path, recorded in answers.items():
            response = httpx2.Response(500) if path in failed else recorded
            offline_fpl.answer(FPL_API + path, response)

    def requested_at(
        time: datetime, run: Callable[..., None], *, at: datetime | None = None
    ) -> set[str]:
        nonlocal now
        now = time
        offline_fpl.requests.clear()
        run(at=at)
        requested = {
            str(request.url).removeprefix(FPL_API) for request in offline_fpl.requests
        }
        return requested.intersection(answers)

    fpl_answers(set())
    with running(app) as run:
        # Everything is collected a minute before the full sync.
        requested_at(now, run)
        fpl_answers(failing)
        assert requested_at(lockdown, run, at=lockdown) == set(answers)

    fpl_answers(set())
    with running(app) as run:
        # The data of the collections that failed is 2 minutes old.
        assert requested_at(lockdown + minute, run) == failing
        with session_factory() as session:
            for path in failing:
                row = session.get_one(CollectorSnapshot, names[path])
                assert (row.status, row.fetched_at) == ("ok", lockdown + minute)

        assert requested_at(lockdown + 2 * minute, run) == set()


@pytest.mark.parametrize(
    ("full_sync_is_running", "morning", "picked_up"),
    [
        # A check falls due while the 09:01 sync is still running. What that sync
        # collected has since grown old enough for the check after.
        pytest.param(
            True,
            datetime(2026, 12, 22, 9, 1, tzinfo=UTC),
            {"bootstrap-static/", "fixtures/"},
            id="check-during-the-09:01-sync",
        ),
        # The 09:01 sync of the morning after gameweek 16 falls due during a check:
        # everything is wanted, the final points included.
        pytest.param(
            False,
            datetime(2026, 12, 22, 9, 1, tzinfo=UTC),
            {
                "bootstrap-static/",
                "fixtures/",
                "team/set-piece-notes/",
                "event/16/live/",
            },
            id="09:01-sync-during-a-check",
        ),
        # A day later the 09:01 sync has nothing to collect.
        pytest.param(
            False,
            datetime(2026, 12, 23, 9, 1, tzinfo=UTC),
            set(),
            id="09:01-sync-of-another-day-during-a-check",
        ),
    ],
)
def test_a_timed_sync_that_falls_due_while_another_runs_is_skipped_until_the_next_check(
    app,
    session_factory,
    offline_fpl,
    fpl,
    logs,
    full_sync_is_running,
    morning,
    picked_up,
):
    minute = timedelta(minutes=1)
    now = morning - 2 * minute
    app.dependency_overrides[get_clock] = lambda: lambda: now
    # FPL has checked the data of gameweek 16: its points are final.
    bootstrap = fpl("bootstrap-static")
    for event in bootstrap["events"]:
        if event["id"] == 16:
            event.update(finished=True, data_checked=True)
    fixtures = fpl("fixtures")
    for fixture in fixtures:
        if fixture["event"] == 16:
            fixture.update(started=True, finished_provisional=True)
    for path, data in (("bootstrap-static/", bootstrap), ("fixtures/", fixtures)):
        offline_fpl.answer(FPL_API + path, httpx2.Response(200, json=data))
    notes_url = FPL_API + "team/set-piece-notes/"
    paths = (
        "bootstrap-static/",
        "fixtures/",
        "team/set-piece-notes/",
        "event/16/live/",
    )

    def requested() -> set[str]:
        urls = {str(request.url) for request in offline_fpl.requests}
        offline_fpl.requests.clear()
        return {url.removeprefix(FPL_API) for url in urls}.intersection(paths)

    def rows() -> set[tuple[object, ...]]:
        with session_factory() as session:
            return {
                (row.name, row.status, row.fetched_at, row.expires_at, row.detail)
                for row in session.scalars(select(CollectorSnapshot))
            }

    finished = Queue()
    with running(app, finished) as run:
        run()
        # The set-piece notes are due again, for the sync that is to be held up.
        with session_factory.begin() as session:
            session.get_one(CollectorSnapshot, "set-piece-notes").fetched_at = (
                morning - timedelta(hours=25)
            )
        held = offline_fpl.hold(notes_url)
        try:
            if full_sync_is_running:
                now = morning
                run(at=morning, until=held.arrived)
            else:
                now = morning - minute
                run(until=held.arrived)
            # FPL answers any later request at once.
            offline_fpl.hold(notes_url).release()
            offline_fpl.requests.clear()
            before = rows()

            if full_sync_is_running:
                now = morning + 31 * minute
                run()
                next_check = morning + 32 * minute
            else:
                now = morning
                run(at=morning)
                next_check = morning + minute
            assert requested() == set()
            assert rows() == before
        finally:
            held.release()
        assert finished.get(timeout=10).exception is None
        requested()

        now = next_check
        run()
        assert requested() == picked_up

        now = next_check + minute
        run()
        assert requested() == set()

    assert [record for record in logs() if record["level"] == "error"] == []


def test_live_points_are_collected_every_2_minutes_from_kickoff_until_full_time(
    app, session_factory, offline_fpl, fpl
):
    # The one recorded match of gameweek 16 that is not yet played.
    kickoff = datetime(2026, 12, 21, 20, tzinfo=UTC)
    match_id = 9155
    ttl = timedelta(minutes=2)
    moment = timedelta(microseconds=1)
    now = kickoff
    app.dependency_overrides[get_clock] = lambda: lambda: now

    # As after a deadline, before FPL moves its flags: only the clock says it is 16.
    bootstrap = fpl("bootstrap-static")
    for event in bootstrap["events"]:
        event["is_current"] = event["id"] == 15
        event["is_next"] = event["id"] == 16
    offline_fpl.answer(
        FPL_API + "bootstrap-static/", httpx2.Response(200, json=bootstrap)
    )

    def age_live_points(
        fetched_at: datetime, status: CollectorStatus = CollectorStatus.OK
    ) -> None:
        with session_factory.begin() as session:
            session.merge(
                CollectorSnapshot(
                    name="live-points", fetched_at=fetched_at, status=status
                )
            )

    def live_requests_at(time: datetime, run: Callable[..., None]) -> list[str]:
        nonlocal now
        now = time
        offline_fpl.requests.clear()
        run()
        return [
            str(request.url).removeprefix(FPL_API)
            for request in offline_fpl.requests
            if str(request.url).endswith("/live/")
        ]

    def live_row() -> tuple[str, datetime | None, datetime | None, str | None]:
        with session_factory() as session:
            row = session.get_one(CollectorSnapshot, "live-points")
            return row.status, row.fetched_at, row.expires_at, row.detail

    age_live_points(kickoff - 2 * ttl)
    with running(app) as run:
        # Older than 2 minutes, but the match has not kicked off.
        assert live_requests_at(kickoff - moment, run) == []

        # The stored fixture, fetched just before, does not yet say it has started.
        assert live_requests_at(kickoff, run) == ["event/16/live/"]
        assert live_row() == ("ok", kickoff, kickoff + ttl, None)
        with session_factory() as session:
            assert set(
                session.execute(
                    select(
                        PlayerPoints.gameweek_id,
                        PlayerPoints.player_id,
                        PlayerPoints.total_points,
                    )
                )
            ) == {
                (16, element["id"], element["stats"]["total_points"])
                for element in fpl("event-16-live")["elements"]
            }

        assert live_requests_at(kickoff + ttl, run) == []
        assert live_requests_at(kickoff + ttl + moment, run) == ["event/16/live/"]

        # The fixtures that this run collects again say that the match is over.
        fixtures = fpl("fixtures")
        for fixture in fixtures:
            if fixture["id"] == match_id:
                fixture.update(started=True, finished_provisional=True)
        offline_fpl.answer(FPL_API + "fixtures/", httpx2.Response(200, json=fixtures))
        full_time = kickoff + timedelta(hours=2)
        age_live_points(full_time - ttl - moment)
        assert live_requests_at(full_time, run) == []
        with session_factory() as session:
            assert session.get_one(Fixture, match_id).finished_provisional

        # After a failed attempt the age of the data does not matter.
        age_live_points(full_time, CollectorStatus.FAILED)
        assert live_requests_at(full_time + moment, run) == ["event/16/live/"]


def test_only_a_match_of_the_current_gameweek_with_a_kickoff_time_is_in_play(
    app, session_factory, offline_fpl, fpl, logs
):
    # In gameweek 16, while its last match is played.
    kickoff = datetime(2026, 12, 21, 20, tzinfo=UTC)
    before_the_season = datetime(2026, 8, 20, 12, tzinfo=UTC)
    now = before_the_season
    app.dependency_overrides[get_clock] = lambda: lambda: now
    # Of gameweeks 16, 15 and 17.
    last_match, earlier_match, next_match = 9155, 9145, 9161

    def fpl_has_fixtures(changes: dict[int, dict[str, object]]) -> None:
        fixtures = fpl("fixtures")
        for fixture in fixtures:
            fixture.update(changes.get(fixture["id"], {}))
        offline_fpl.answer(FPL_API + "fixtures/", httpx2.Response(200, json=fixtures))

    def live_requests_at(time: datetime, run: Callable[..., None]) -> int:
        nonlocal now
        now = time
        offline_fpl.requests.clear()
        run()
        return sum(str(r.url).endswith("/live/") for r in offline_fpl.requests)

    def live_row() -> CollectorSnapshot | None:
        with session_factory() as session:
            return session.get(CollectorSnapshot, "live-points")

    # Kicked off and unfinished, but no deadline has passed: no gameweek is current.
    fpl_has_fixtures({last_match: {"kickoff_time": "2026-08-15T14:00:00Z"}})
    with running(app) as run:
        assert live_requests_at(before_the_season, run) == 0
        assert live_row() is None
        assert [record for record in logs() if record["level"] == "error"] == []

        # With no row yet, the run that collects the fixtures collects the points.
        fpl_has_fixtures({})
        assert live_requests_at(kickoff, run) == 1

        # The current gameweek's match loses its kickoff time, FPL has not yet called
        # an earlier gameweek's match over, and the kickoff time of an unfinished
        # match of the next gameweek has passed.
        fpl_has_fixtures(
            {
                last_match: {"kickoff_time": None, "started": None},
                earlier_match: {"finished_provisional": False, "finished": False},
                next_match: {"kickoff_time": "2026-12-21T19:00:00Z"},
            }
        )
        later = kickoff + timedelta(hours=1)
        with session_factory.begin() as session:
            session.get_one(CollectorSnapshot, "live-points").fetched_at = (
                later - timedelta(minutes=2, microseconds=1)
            )
        assert live_requests_at(later, run) == 0
        with session_factory() as session:
            assert session.get_one(Fixture, last_match).kickoff_time is None
            assert not session.get_one(Fixture, earlier_match).finished_provisional
            assert session.get_one(Fixture, next_match).kickoff_time < later


def test_with_no_match_in_play_live_points_are_collected_every_30_minutes_until_final(
    app, session_factory, offline_fpl, fpl
):
    # In gameweek 16, before its last match, which the fixtures never call over.
    collected_at = datetime(2026, 12, 21, 12, tzinfo=UTC)
    ttl = timedelta(minutes=30)
    moment = timedelta(microseconds=1)
    now = collected_at
    app.dependency_overrides[get_clock] = lambda: lambda: now

    def live_requests_at(time: datetime, run: Callable[..., None]) -> int:
        nonlocal now
        now = time
        offline_fpl.requests.clear()
        run()
        return sum(str(r.url).endswith("/live/") for r in offline_fpl.requests)

    def live_row() -> tuple[str, datetime | None, datetime | None]:
        with session_factory() as session:
            row = session.get_one(CollectorSnapshot, "live-points")
            return row.status, row.fetched_at, row.expires_at

    with running(app) as run:
        assert live_requests_at(collected_at, run) == 1
        assert live_requests_at(collected_at + ttl, run) == 0
        later = collected_at + ttl + moment
        assert live_requests_at(later, run) == 1
        assert live_row() == ("ok", later, later + ttl)

        # The next day FPL has checked the gameweek's data and corrected a score,
        # and the points held are a minute old.
        finalized_at = datetime(2026, 12, 22, 9, tzinfo=UTC)
        bootstrap = fpl("bootstrap-static")
        for event in bootstrap["events"]:
            if event["id"] == 16:
                event.update(finished=True, data_checked=True)
        live = fpl("event-16-live")
        corrected = live["elements"][0]
        corrected["stats"]["total_points"] += 1
        for path, data in (
            ("bootstrap-static/", bootstrap),
            ("event/16/live/", live),
        ):
            offline_fpl.answer(FPL_API + path, httpx2.Response(200, json=data))
        with session_factory.begin() as session:
            session.get_one(CollectorSnapshot, "live-points").fetched_at = (
                finalized_at - timedelta(minutes=1)
            )

        assert live_requests_at(finalized_at, run) == 1
        assert live_row() == ("ok", finalized_at, None)
        with session_factory() as session:
            points = session.get_one(PlayerPoints, (corrected["id"], 16))
            assert points.total_points == corrected["stats"]["total_points"]

        # Past both TTLs, with the last match's kickoff passed.
        for later in (
            finalized_at + timedelta(minutes=2) + moment,
            finalized_at + ttl + moment,
            finalized_at + timedelta(days=1),
        ):
            assert live_requests_at(later, run) == 0

    with running(app) as run:
        assert live_requests_at(finalized_at + timedelta(days=2), run) == 0


@pytest.mark.parametrize(
    "collected_before",
    [
        pytest.param(True, id="after-an-earlier-collection"),
        pytest.param(False, id="first-start-after-the-gameweek-is-final"),
    ],
)
def test_the_final_live_points_are_tried_at_each_check_until_a_collection_succeeds(
    app, session_factory, offline_fpl, fpl, collected_before
):
    # The next day, when FPL has checked the data of gameweek 16.
    finalized_at = datetime(2026, 12, 22, 9, tzinfo=UTC)
    minute = timedelta(minutes=1)
    now = finalized_at
    app.dependency_overrides[get_clock] = lambda: lambda: now
    bootstrap = fpl("bootstrap-static")
    live_url = FPL_API + "event/16/live/"

    def fpl_has_checked_the_gameweek() -> None:
        for event in bootstrap["events"]:
            if event["id"] == 16:
                event.update(finished=True, data_checked=True)
        offline_fpl.answer(
            FPL_API + "bootstrap-static/", httpx2.Response(200, json=bootstrap)
        )
        offline_fpl.answer(live_url, httpx2.ConnectError("[Errno 111] refused"))

    def live_requested_at(time: datetime, run: Callable[..., None]) -> bool:
        nonlocal now
        now = time
        offline_fpl.requests.clear()
        run()
        return any(str(r.url) == live_url for r in offline_fpl.requests)

    def live_row() -> tuple[str, datetime | None, datetime | None]:
        with session_factory() as session:
            row = session.get_one(CollectorSnapshot, "live-points")
            return row.status, row.fetched_at, row.expires_at

    if collected_before:
        with running(app) as run:
            assert live_requested_at(finalized_at - timedelta(days=1), run)
        # A minute old when the gameweek is first seen checked.
        with session_factory.begin() as session:
            session.get_one(CollectorSnapshot, "live-points").fetched_at = (
                finalized_at - minute
            )
    fpl_has_checked_the_gameweek()

    with running(app) as run:
        assert live_requested_at(finalized_at, run)
        assert live_row()[0] == "failed"
        assert live_requested_at(finalized_at + minute, run)

    # After a restart, with FPL still failing and then answering again.
    with running(app) as run:
        assert live_requested_at(finalized_at + 2 * minute, run)
        live = fpl("event-16-live")
        corrected = live["elements"][0]
        corrected["stats"]["total_points"] += 1
        offline_fpl.answer(live_url, httpx2.Response(200, json=live))
        succeeded_at = finalized_at + 3 * minute
        assert live_requested_at(succeeded_at, run)
        assert live_row() == ("ok", succeeded_at, None)
        with session_factory() as session:
            points = session.get_one(PlayerPoints, (corrected["id"], 16))
            assert points.total_points == corrected["stats"]["total_points"]
        assert not live_requested_at(succeeded_at + timedelta(hours=1), run)

    with running(app) as run:
        assert not live_requested_at(succeeded_at + timedelta(days=1), run)


@pytest.mark.parametrize("previous_is_final", [True, False], ids=["final", "young"])
@pytest.mark.parametrize(
    "new_is_final", [False, True], ids=["at-its-deadline", "final-after-an-outage"]
)
def test_the_live_points_of_a_new_current_gameweek_are_due_at_once(
    app, session_factory, offline_fpl, fpl, previous_is_final, new_is_final
):
    deadline = datetime(2026, 12, 26, 11, tzinfo=UTC)  # of gameweek 17
    ttl = timedelta(minutes=30)
    moment = timedelta(microseconds=1)
    before = deadline - moment
    now = before
    app.dependency_overrides[get_clock] = lambda: lambda: now
    bootstrap = fpl("bootstrap-static")
    live = fpl("event-16-live")
    live["elements"][0]["stats"]["total_points"] += 1
    offline_fpl.answer(FPL_API + "event/17/live/", httpx2.Response(200, json=live))

    def fpl_has_checked(gameweek_id: int) -> None:
        for event in bootstrap["events"]:
            if event["id"] == gameweek_id:
                event.update(finished=True, data_checked=True)
        offline_fpl.answer(
            FPL_API + "bootstrap-static/", httpx2.Response(200, json=bootstrap)
        )

    def live_requests_at(time: datetime, run: Callable[..., None]) -> list[str]:
        nonlocal now
        now = time
        offline_fpl.requests.clear()
        run()
        return [
            str(request.url).removeprefix(FPL_API)
            for request in offline_fpl.requests
            if str(request.url).endswith("/live/")
        ]

    def live_row() -> tuple[str, datetime | None, datetime | None]:
        with session_factory() as session:
            row = session.get_one(CollectorSnapshot, "live-points")
            return row.status, row.fetched_at, row.expires_at

    if previous_is_final:
        fpl_has_checked(16)
    # The points of gameweek 16 are a microsecond old at the deadline of 17.
    with running(app) as run:
        assert live_requests_at(before, run) == ["event/16/live/"]

    first_seen = deadline
    if new_is_final:
        first_seen = deadline + timedelta(days=2)
        fpl_has_checked(17)
    expires_at = None if new_is_final else first_seen + ttl

    with running(app) as run:
        assert live_requests_at(first_seen, run) == ["event/17/live/"]
        assert live_row() == ("ok", first_seen, expires_at)
        with session_factory() as session:
            assert set(
                session.execute(
                    select(PlayerPoints.player_id, PlayerPoints.total_points).where(
                        PlayerPoints.gameweek_id == 17
                    )
                )
            ) == {
                (element["id"], element["stats"]["total_points"])
                for element in live["elements"]
            }

        if new_is_final:
            assert live_requests_at(first_seen + timedelta(days=1), run) == []
        else:
            assert live_requests_at(first_seen + ttl, run) == []
            later = first_seen + ttl + moment
            assert live_requests_at(later, run) == ["event/17/live/"]


@pytest.mark.parametrize(
    ("gameweek_id", "collected_at", "checked_at"),
    [
        pytest.param(
            16,
            datetime(2026, 12, 21, 12, tzinfo=UTC),
            datetime(2026, 12, 22, 9, tzinfo=UTC),
            id="first-collection-ever",
        ),
        pytest.param(
            17,
            datetime(2026, 12, 26, 11, tzinfo=UTC),
            datetime(2026, 12, 28, 11, tzinfo=UTC),
            id="first-after-a-final-gameweek",
        ),
    ],
)
def test_losing_the_write_after_a_first_live_collection_does_not_make_it_final(
    app, session_factory, offline_fpl, fpl, gameweek_id, collected_at, checked_at
):
    now = collected_at
    app.dependency_overrides[get_clock] = lambda: lambda: now
    bootstrap = fpl("bootstrap-static")
    live = fpl("event-16-live")
    live_path = f"event/{gameweek_id}/live/"
    offline_fpl.answer(FPL_API + live_path, httpx2.Response(200, json=live))

    def fpl_has_checked(checked_id: int) -> None:
        for event in bootstrap["events"]:
            if event["id"] == checked_id:
                event.update(finished=True, data_checked=True)
        offline_fpl.answer(
            FPL_API + "bootstrap-static/", httpx2.Response(200, json=bootstrap)
        )

    def stored_points() -> set[tuple[int, int]]:
        with session_factory() as session:
            return set(
                session.execute(
                    select(PlayerPoints.player_id, PlayerPoints.total_points).where(
                        PlayerPoints.gameweek_id == gameweek_id
                    )
                )
            )

    def answered_points() -> set[tuple[int, int]]:
        return {
            (element["id"], element["stats"]["total_points"])
            for element in live["elements"]
        }

    if gameweek_id == 17:
        # The row then says that the points of gameweek 16 are final.
        fpl_has_checked(16)
        now = collected_at - timedelta(microseconds=1)
        with running(app) as run:
            run()
        now = collected_at

    # Once the collector has committed the points, the database refuses any write to
    # the row that is not another fetch.
    with session_factory.begin() as session:
        session.execute(
            text(
                "CREATE TRIGGER lose_the_write BEFORE UPDATE ON collector_snapshot "
                "WHEN NEW.name = 'live-points' AND NEW.fetched_at IS OLD.fetched_at "
                "AND EXISTS (SELECT 1 FROM player_points "
                f"WHERE gameweek_id = {gameweek_id}) "
                "BEGIN SELECT RAISE(ABORT, 'the write is lost'); END"
            )
        )

    with running(app) as run:
        run(may_raise=True)
        assert stored_points() == answered_points()
        with session_factory.begin() as session:
            session.execute(text("DROP TRIGGER lose_the_write"))

        fpl_has_checked(gameweek_id)
        live["elements"][0]["stats"]["total_points"] += 1
        offline_fpl.answer(FPL_API + live_path, httpx2.Response(200, json=live))
        offline_fpl.requests.clear()
        now = checked_at
        run()
        assert FPL_API + live_path in [str(r.url) for r in offline_fpl.requests]
        assert stored_points() == answered_points()


def test_the_entrys_data_that_applies_is_collected_once_it_is_an_hour_old(
    app, session_factory, offline_fpl, fpl, logs
):
    # After gameweek 16's deadline, and days before the next one.
    first = datetime(2026, 12, 23, 9, tzinfo=UTC)
    later = first + timedelta(minutes=1)
    hour = timedelta(hours=1)
    moment = timedelta(microseconds=1)
    now = first
    app.dependency_overrides[get_clock] = lambda: lambda: now

    entry = "entry/90000001/"
    picks = "entry/90000001/event/16/picks/"
    standings = "leagues-classic/80000001/standings/"
    rivals = [
        result["entry"]
        for result in fpl("leagues-classic-80000001-standings")["standings"]["results"]
    ]
    histories = [f"entry/{rival}/history/" for rival in [*rivals, 90_000_001]]
    offline_fpl.answer(
        FPL_API + picks,
        httpx2.Response(200, json=fpl("entry-90000001-event-16-picks")),
    )
    for history in histories:
        offline_fpl.answer(
            FPL_API + history,
            httpx2.Response(200, json=fpl("entry-90000001-history")),
        )

    # Connected by its public ID. The selected league is one the entry has since left.
    with session_factory.begin() as session:
        session.add(FplCredential(id=1, entry_id=90_000_001, updated_at=first))
        session.add(
            League(
                id=80_000_099,
                name="Made-up Former League",
                league_type=LeagueType.CLASSIC,
                selected=True,
                member_count=10,
                entry_rank=1,
            )
        )

    names = ("entry-leagues", "my-team", "league-standings", "rival-chips")

    def rows() -> dict[str, tuple[str, datetime | None, datetime | None]]:
        with session_factory() as session:
            return {
                row.name: (row.status, row.fetched_at, row.expires_at)
                for row in session.scalars(select(CollectorSnapshot))
                if row.name in names
            }

    def collected(time: datetime) -> tuple[str, datetime, datetime]:
        return "ok", time, time + hour

    def requested_at(time: datetime, run: Callable[..., None]) -> list[str]:
        """What a check at `time` asks FPL for about entries and leagues."""
        nonlocal now
        now = time
        offline_fpl.requests.clear()
        run()
        paths = [str(r.url).removeprefix(FPL_API) for r in offline_fpl.requests]
        return [p for p in paths if p.startswith(("entry/", "leagues-classic/"))]

    with running(app) as run:
        # Nothing is stored yet, not even the gameweeks the picks are read by.
        assert sorted(requested_at(first, run)) == [entry, picks]
        without_a_league = dict.fromkeys(("entry-leagues", "my-team"), collected(first))
        assert rows() == without_a_league
        assert requested_at(first, run) == []
        assert rows() == without_a_league

        with session_factory.begin() as session:
            assert choose_league(session, 80_000_001)
        requested = requested_at(later, run)
        # The own entry is not in these standings, so its place is read from it.
        assert requested[:1] == [standings]
        assert sorted(requested) == sorted([standings, entry, *histories])
        of_the_league = dict.fromkeys(
            ("league-standings", "rival-chips"), collected(later)
        )
        assert rows() == without_a_league | of_the_league

        assert requested_at(first + hour, run) == []
        assert sorted(requested_at(first + hour + moment, run)) == [entry, picks]
        assert requested_at(later + hour, run) == []
        requested = requested_at(later + hour + moment, run)
        assert requested[:1] == [standings]
        assert sorted(requested) == sorted([standings, entry, *histories])

        # Without an entry, none of it applies, though a league is still selected.
        with session_factory.begin() as session:
            session.get_one(FplCredential, 1).entry_id = None
            session.execute(
                delete(CollectorSnapshot).where(CollectorSnapshot.name.in_(names))
            )
        for _ in range(2):
            assert requested_at(later + 3 * hour, run) == []
            assert rows() == {}

    assert [record for record in logs() if record["level"] == "error"] == []


@pytest.mark.parametrize(
    ("connected", "selected", "applying"),
    [
        pytest.param(
            True,
            True,
            ("entry-leagues", "my-team", "league-standings", "rival-chips"),
            id="entry-and-league",
        ),
        pytest.param(
            True, False, ("entry-leagues", "my-team"), id="entry-without-a-league"
        ),
        pytest.param(False, True, (), id="no-entry"),
    ],
)
def test_the_entrys_data_that_applies_takes_part_in_every_sync_like_all_other(
    app, session_factory, offline_fpl, fpl, logs, connected, selected, applying
):
    # 09:01 UK on the morning after the last match of gameweek 16.
    lockdown = datetime(2026, 12, 22, 9, 1, tzinfo=UTC)
    minute = timedelta(minutes=1)
    now = lockdown - 2 * minute
    app.dependency_overrides[get_clock] = lambda: lambda: now

    standings = fpl("leagues-classic-80000001-standings")["standings"]["results"]
    histories = [
        f"entry/{rival}/history/"
        for rival in [*(result["entry"] for result in standings), 90_000_001]
    ]
    picks = "entry/90000001/event/16/picks/"
    offline_fpl.answer(
        FPL_API + picks,
        httpx2.Response(200, json=fpl("entry-90000001-event-16-picks")),
    )
    for history in histories:
        offline_fpl.answer(
            FPL_API + history,
            httpx2.Response(200, json=fpl("entry-90000001-history")),
        )
    fixtures_url = FPL_API + "fixtures/"
    notes_url = FPL_API + "team/set-piece-notes/"

    urls_of = {
        "entry-leagues": ["entry/90000001/"],
        "my-team": [picks],
        "league-standings": [
            "leagues-classic/80000001/standings/",
            "entry/90000001/",
        ],
        "rival-chips": histories,
    }
    all_that_apply = {url for name in applying for url in urls_of[name]}

    with session_factory.begin() as session:
        if connected:
            session.add(FplCredential(id=1, entry_id=90_000_001, updated_at=now))
        if selected:
            session.add(
                League(
                    id=80_000_001,
                    name="Made-up League",
                    league_type=LeagueType.CLASSIC,
                    selected=True,
                    member_count=10,
                    entry_rank=1,
                )
            )

    def rows() -> dict[str, tuple[str, datetime | None, str | None]]:
        with session_factory() as session:
            return {
                row.name: (row.status, row.fetched_at, row.detail)
                for row in session.scalars(select(CollectorSnapshot))
                if row.name in urls_of
            }

    def collected(time: datetime) -> dict[str, tuple[str, datetime, None]]:
        return dict.fromkeys(applying, ("ok", time, None))

    def requested() -> set[str]:
        """What was asked about entries and leagues since the last call."""
        paths = {str(r.url).removeprefix(FPL_API) for r in offline_fpl.requests}
        offline_fpl.requests.clear()
        return {p for p in paths if p.startswith(("entry/", "leagues-classic/"))}

    finished = Queue()
    with running(app, finished) as run:
        run()
        assert requested() == all_that_apply
        assert rows() == collected(now)

        # The 09:01 sync, though all of it was collected two minutes before.
        now = lockdown
        run(at=lockdown)
        assert requested() == all_that_apply
        assert rows() == collected(lockdown)

        # FPL starts updating the game while the 09:01 sync runs.
        offline_fpl.answer(
            fixtures_url, httpx2.Response(503, json="The game is being updated.")
        )
        updating_at = now = lockdown + minute
        run(at=lockdown)
        assert requested() == set()
        paused = dict.fromkeys(
            applying,
            ("paused", lockdown, "Syncing is paused while FPL updates the game."),
        )
        assert rows() == paused
        offline_fpl.answer(fixtures_url, httpx2.Response(200, json=fpl("fixtures")))

        # A check that starts during the pause.
        now = updating_at + minute
        run()
        assert requested() == set()
        assert rows() == paused

        pause_ends = now = updating_at + timedelta(minutes=5)
        run()
        assert requested() == all_that_apply
        assert rows() == collected(pause_ends)

        # The 09:01 sync falls due while a check waits for the set-piece notes.
        now = pause_ends + minute
        with session_factory.begin() as session:
            session.get_one(CollectorSnapshot, "set-piece-notes").fetched_at = (
                now - timedelta(hours=25)
            )
        held = offline_fpl.hold(notes_url)
        try:
            run(until=held.arrived)
            # FPL answers any later request at once.
            offline_fpl.hold(notes_url).release()
            run(at=lockdown)
            assert requested() == set()
            assert rows() == collected(pause_ends)
        finally:
            held.release()
        assert finished.get(timeout=10).exception is None
        # The check that was held up found none of it due.
        assert requested() == set()

        now = pause_ends + 2 * minute
        run()
        assert requested() == all_that_apply
        assert rows() == collected(now)

    assert [record for record in logs() if record["level"] == "error"] == []


def test_a_sync_asks_for_the_page_of_the_entry_once_for_its_leagues_and_its_place(
    app, session_factory, offline_fpl, fpl
):
    # After gameweek 16's deadline, and days before the next one.
    now = datetime(2026, 12, 23, 9, tzinfo=UTC)
    app.dependency_overrides[get_clock] = lambda: lambda: now
    # The entry is not in these standings, so its place is read from its page.
    standings = fpl("leagues-classic-80000001-standings")["standings"]["results"]
    for entry in [*(result["entry"] for result in standings), 90_000_001]:
        offline_fpl.answer(
            f"{FPL_API}entry/{entry}/history/",
            httpx2.Response(200, json=fpl("entry-90000001-history")),
        )
    offline_fpl.answer(
        FPL_API + "entry/90000001/event/16/picks/",
        httpx2.Response(200, json=fpl("entry-90000001-event-16-picks")),
    )
    page = fpl("entry-90000001")
    (league,) = (
        league for league in page["leagues"]["classic"] if league["id"] == 80_000_001
    )
    with session_factory.begin() as session:
        session.add(FplCredential(id=1, entry_id=90_000_001, updated_at=now))
        session.add(
            League(
                id=80_000_001,
                name="Made-up League",
                league_type=LeagueType.CLASSIC,
                selected=True,
            )
        )

    with running(app) as run:
        # The page of an earlier sync says nothing about a later one.
        for rank in (732, 731):
            league["entry_rank"] = rank
            offline_fpl.answer(
                FPL_API + "entry/90000001/", httpx2.Response(200, json=page)
            )
            offline_fpl.requests.clear()
            run()
            requested = [str(request.url) for request in offline_fpl.requests]
            assert requested.count(FPL_API + "entry/90000001/") == 1
            with session_factory() as session:
                own = select(Rival.rank).where(Rival.entry_id == 90_000_001)
                assert session.scalar(own) == rank
                assert session.get_one(League, 80_000_001).entry_rank == rank
            now += timedelta(hours=1, minutes=1)


def test_missing_picks_of_an_entry_that_played_the_gameweek_are_a_failure(
    app, session_factory, offline_fpl, fpl
):
    # After gameweek 16's deadline, and days before the next one.
    now = datetime(2026, 12, 23, 9, tzinfo=UTC)
    app.dependency_overrides[get_clock] = lambda: lambda: now
    page = FPL_API + "entry/90000001/"
    picks = page + "event/16/picks/"
    # Gameweek 16 is the first one of the entry.
    offline_fpl.answer(
        page,
        httpx2.Response(200, json=fpl("entry-90000001") | {"started_event": 16}),
    )
    offline_fpl.answer(picks, httpx2.Response(404, json={"detail": "Not found."}))
    with session_factory.begin() as session:
        session.add(FplCredential(id=1, entry_id=90_000_001, updated_at=now))

    def team() -> tuple[str, datetime | None]:
        with session_factory() as session:
            row = session.get_one(CollectorSnapshot, "my-team")
            return row.status, row.fetched_at

    with running(app) as run:
        run()
        assert team() == ("failed", None)
        # The page that gave the leagues also says when the entry started.
        requested = [str(request.url) for request in offline_fpl.requests]
        assert requested.count(page) == 1

        # The next check asks again.
        offline_fpl.answer(
            picks, httpx2.Response(200, json=fpl("entry-90000001-event-16-picks"))
        )
        now += timedelta(minutes=1)
        run()
        assert team() == ("ok", now)


@pytest.mark.parametrize(
    ("answer", "recorded"),
    [
        pytest.param(None, "ok", id="200"),
        pytest.param(
            httpx2.Response(403, json={"detail": "Forbidden."}), "failed", id="403"
        ),
        pytest.param(
            httpx2.Response(503, json="The game is being updated."), "paused", id="503"
        ),
    ],
)
@pytest.mark.parametrize("change", ["none", "disconnected", "replaced", "other-league"])
@pytest.mark.parametrize(
    "collection", ["entry-leagues", "my-team", "league-standings", "rival-chips"]
)
def test_an_outcome_is_recorded_only_for_the_entry_and_league_still_there(
    app, session_factory, offline_fpl, fpl, collection, change, answer, recorded
):
    # After gameweek 16's deadline, and days before the next one.
    now = datetime(2026, 12, 23, 9, tzinfo=UTC)
    app.dependency_overrides[get_clock] = lambda: lambda: now
    # When another entry is connected, while the sync waits for FPL.
    connected_at = now + timedelta(minutes=1)
    app.dependency_overrides[current_time] = lambda: connected_at
    # In the order in which a sync collects them.
    names = ("entry-leagues", "my-team", "league-standings", "rival-chips")
    of_the_league = ("league-standings", "rival-chips")
    # The collection is of an entry, or a league, that has gone when FPL answers.
    gone = change in ("disconnected", "replaced") or (
        change == "other-league" and collection in of_the_league
    )

    # The entry is alone at the top of either league: it is the one rival.
    standings = fpl("leagues-classic-80000001-standings")
    results = standings["standings"]["results"]
    results[:] = [dict(results[0], entry=90_000_001)]
    for league in (80_000_001, 80_000_002):
        offline_fpl.answer(
            f"{FPL_API}leagues-classic/{league}/standings/",
            httpx2.Response(200, json=standings),
        )
    # The other entry's only private league is the selected one.
    other_entry = fpl("entry-90000001")
    other_entry["id"] = 90_000_002
    other_entry["leagues"]["classic"] = [
        league
        for league in other_entry["leagues"]["classic"]
        if league["league_type"] != "x" or league["id"] == 80_000_001
    ]
    offline_fpl.answer(
        FPL_API + "entry/90000002/", httpx2.Response(200, json=other_entry)
    )
    for entry in (90_000_001, 90_000_002):
        offline_fpl.answer(
            f"{FPL_API}entry/{entry}/event/16/picks/",
            httpx2.Response(200, json=fpl("entry-90000001-event-16-picks")),
        )
        offline_fpl.answer(
            f"{FPL_API}entry/{entry}/history/",
            httpx2.Response(200, json=fpl("entry-90000001-history")),
        )
    url = (
        FPL_API
        + {
            "entry-leagues": "entry/90000001/",
            "my-team": "entry/90000001/event/16/picks/",
            "league-standings": "leagues-classic/80000001/standings/",
            "rival-chips": "entry/90000001/history/",
        }[collection]
    )
    # Without an answer of its own, FPL answers it as above.
    if answer is not None:
        offline_fpl.answer(url, answer)

    with session_factory.begin() as session:
        session.add(FplCredential(id=1, entry_id=90_000_001, updated_at=now))
        for league in (80_000_001, 80_000_002):
            session.add(
                League(
                    id=league,
                    name=f"Made-up League {league}",
                    league_type=LeagueType.CLASSIC,
                    selected=league == 80_000_001,
                    member_count=10,
                    entry_rank=1,
                )
            )

    def row(name: str) -> tuple[object, ...] | None:
        with session_factory() as session:
            found = session.get(CollectorSnapshot, name)
            return found and (
                found.status,
                found.fetched_at,
                found.expires_at,
                found.detail,
            )

    def status(name: str) -> object:
        found = row(name)
        return found and found[0]

    finished = Queue()
    clients: list[TestClient] = []
    with running(app, finished, clients) as run:
        held = offline_fpl.hold(url)
        try:
            run(until=held.arrived)
            if change == "disconnected":
                with session_factory.begin() as session:
                    session.delete(session.get_one(FplCredential, 1))
            elif change == "replaced":
                clients[0].post(
                    "/api/auth/connect", json={"entry_id": 90_000_002}
                ).raise_for_status()
            elif change == "other-league":
                with session_factory.begin() as session:
                    assert choose_league(session, 80_000_002)
            before = row(collection)
            if change == "replaced":
                # Connecting collects the new entry's leagues, and nothing else of it.
                expires_at = connected_at + timedelta(hours=1)
                of_the_connection = ("ok", connected_at, expires_at, None)
                assert before == (
                    of_the_connection if collection == "entry-leagues" else None
                )
        finally:
            held.release()
        assert finished.get(timeout=10).exception is None

        if gone:
            assert row(collection) == before
        else:
            found = row(collection)
            assert found is not None
            assert found[:2] == (recorded, now if recorded == "ok" else None)

        if collection == "rival-chips":
            with session_factory() as session:
                chips = list(session.scalars(select(Rival.chips_used)))
            played = [
                {"name": chip["name"], "event": chip["event"]}
                for chip in fpl("entry-90000001-history")["chips"]
            ]
            assert played
            # Connecting another entry removes the rivals.
            of_the_rival = [played if recorded == "ok" and not gone else []]
            assert chips == ([] if change == "replaced" else of_the_rival)

        if recorded == "paused":
            # What applies and was still to be collected is held back.
            later = names[names.index(collection) + 1 :]
            if change == "disconnected":
                assert [row(name) for name in later] == [None] * len(later)
            else:
                assert [status(name) for name in later] == ["paused"] * len(later)

            # The pause holds back what falls due a minute later.
            with session_factory.begin() as session:
                session.get_one(CollectorSnapshot, "set-piece-notes").fetched_at = (
                    now - timedelta(hours=25)
                )
            now += timedelta(minutes=1)
            offline_fpl.requests.clear()
            run()
            assert offline_fpl.requests == []
            assert status("set-piece-notes") == "paused"
