from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import UTC, datetime, timedelta
from queue import Queue

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.auth.models import FplCredential, VaultKey
from app.auth.vault import key_fingerprint
from app.fpl.freshness import current_time
from app.fpl.leagues import choose_league, store_entry_leagues
from app.fpl.models import League, LeagueType
from app.scheduler.jobs import get_clock
from app.sync.models import CollectorSnapshot, CollectorStatus
from app.sync.runner import SyncGuard
from tests.auth.test_router import WatchedLock
from tests.fpl.test_collector import AUTHORITY, MASTER_KEY, connect
from tests.sync.test_runner import running

FPL_API = "https://fantasy.premierleague.com/api/"


class WatchedGuard(SyncGuard, WatchedLock):
    """Tells when a sync has to wait for the running one."""


def watch_guard(app: FastAPI) -> WatchedGuard:
    """The guard of the syncs of `app`, once it is started."""
    guard = WatchedGuard()

    async def watched_guard():
        yield guard

    app.dependency_overrides[SyncGuard] = watched_guard
    return guard


def pressed_during_a_check(
    run: Callable[..., None],
    finished: Queue,
    client: TestClient,
    guard: WatchedGuard,
    offline_fpl,
    url: str,
) -> httpx2.Response:
    """Sync Now's answer when pressed while a timed check waits for FPL to answer `url`.

    It asserts that Sync Now waits for the check and requests nothing meanwhile.
    `offline_fpl.requests` then holds what was requested once the check was answered.
    """
    held = offline_fpl.hold(url)
    with ThreadPoolExecutor() as threads:
        try:
            run(until=held.arrived)
            # FPL answers any later request at once.
            offline_fpl.hold(url).release()
            offline_fpl.requests.clear()
            pressed = threads.submit(client.post, "/api/sync")
            wait([guard.waited_for, pressed], timeout=10, return_when=FIRST_COMPLETED)
            assert not pressed.done()
            assert guard.waited_for.done()
            assert offline_fpl.requests == []
        finally:
            held.release()
        response = pressed.result(timeout=10)
    assert finished.get(timeout=10).exception is None
    return response


def connect_leagues(session_factory, fpl, now: datetime) -> None:
    """Store the leagues of entry 90000001 as connecting it at `now` does.

    League 80000001 is selected.
    """
    leagues = fpl("entry-90000001")["leagues"]["classic"]
    with session_factory.begin() as session:
        private = [league for league in leagues if league["league_type"] == "x"]
        store_entry_leagues(session, private, now)
        assert choose_league(session, 80_000_001)


def sync_once(app: FastAPI) -> None:
    """Collect all that applies, as Sync Now does, and stop the application again."""
    with TestClient(app) as client:
        client.post("/api/sync").raise_for_status()


def stored_rows(session_factory) -> dict[str, tuple[str, datetime | None]]:
    """The status and the time of collection of each stored collection."""
    with session_factory() as session:
        return {
            row.name: (row.status, row.fetched_at)
            for row in session.scalars(select(CollectorSnapshot))
        }


@pytest.mark.parametrize("during_a_check", [False, True], ids=["alone", "during"])
@pytest.mark.parametrize(
    "setup", ["working", "lapsed", "no-key", "wrong-key", "no-league", "no-entry"]
)
def test_sync_now_collects_everything_whatever_its_age_and_says_what_became_of_it(
    request, monkeypatch, offline_fpl, fpl, setup, during_a_check
):
    # Before `app`, whose settings are read once.
    if setup != "no-key":
        key = "m" * 32 if setup == "wrong-key" else MASTER_KEY
        monkeypatch.setenv("PREMONITION_MASTER_KEY", key)
    app = request.getfixturevalue("app")
    session_factory = request.getfixturevalue("session_factory")

    # After gameweek 16's deadline, and days before the next one.
    now = datetime(2026, 12, 23, 9, tzinfo=UTC)
    app.dependency_overrides[current_time] = lambda: now
    app.dependency_overrides[get_clock] = lambda: lambda: now

    # Gameweek 16 is finalized, so its live points are final once collected.
    bootstrap = fpl("bootstrap-static")
    (current,) = (event for event in bootstrap["events"] if event["is_current"])
    current.update(finished=True, data_checked=True)
    offline_fpl.answer(
        FPL_API + "bootstrap-static/", httpx2.Response(200, json=bootstrap)
    )
    # FPL serves the set-piece notes once, and no more after that.
    offline_fpl.answer(
        FPL_API + "team/set-piece-notes/",
        httpx2.Response(200, json=fpl("set-piece-notes")),
        httpx2.Response(404),
    )

    # Whether the stored sign-in works.
    signed_in = setup in ("working", "no-league")

    standings = fpl("leagues-classic-80000001-standings")["standings"]["results"]
    picks = "entry/90000001/event/16/picks/"
    my_team = "my-team/90000001/"
    offline_fpl.answer(
        FPL_API + picks,
        httpx2.Response(200, json=fpl("entry-90000001-event-16-picks")),
    )
    offline_fpl.answer(
        FPL_API + my_team, httpx2.Response(200, json=fpl("my-team-90000001"))
    )
    histories = [
        f"entry/{rival}/history/"
        for rival in [*(result["entry"] for result in standings), 90_000_001]
    ]
    for history in histories:
        offline_fpl.answer(
            FPL_API + history,
            httpx2.Response(200, json=fpl("entry-90000001-history")),
        )

    of_everyone = ["bootstrap-static", "fixtures", "live-points", "set-piece-notes"]
    of_the_entry = ["entry-leagues", "my-team"]
    of_the_league = ["league-standings", "rival-chips"]
    applying = of_everyone.copy()
    if setup != "no-entry":
        applying += of_the_entry
        if setup != "no-league":
            applying += of_the_league

    if setup != "no-entry":
        # A token still good while the sign-in works, and otherwise one due for a
        # refresh.
        connect(session_factory, now + timedelta(days=1 if signed_in else -1))
    with session_factory.begin() as session:
        if setup != "no-entry":
            # Connected days before the sign-in could lapse.
            session.get_one(FplCredential, 1).updated_at = now - timedelta(days=2)
        if setup == "lapsed":
            session.get_one(FplCredential, 1).lapsed_at = now - timedelta(days=1)
        if setup in ("no-key", "wrong-key"):
            # The key the stored tokens are encrypted under.
            session.add(
                VaultKey(
                    id=1,
                    key_fingerprint=key_fingerprint(MASTER_KEY),
                    created_at=now - timedelta(days=2),
                )
            )
    # All that applies was collected a minute before, the live points for good.
    asked_at = now
    before = now = asked_at - timedelta(minutes=1)
    if setup not in ("no-league", "no-entry"):
        connect_leagues(session_factory, fpl, before)
    sync_once(app)
    now = asked_at
    offline_fpl.requests.clear()
    assert stored_rows(session_factory) == dict.fromkeys(applying, ("ok", before))

    if during_a_check:
        # A later try at the notes failed: a timed check tries again, and is held up.
        with session_factory.begin() as session:
            row = session.get_one(CollectorSnapshot, "set-piece-notes")
            row.status = CollectorStatus.FAILED
            row.detail = "The data could not be collected from FPL."

    notes = FPL_API + "team/set-piece-notes/"
    guard = watch_guard(app)
    finished = Queue()
    clients: list[TestClient] = []
    with running(app, finished, clients) as run:
        (client,) = clients
        if during_a_check:
            response = pressed_during_a_check(
                run, finished, client, guard, offline_fpl, notes
            )
        else:
            response = client.post("/api/sync")

        requested = {str(r.url).removeprefix(FPL_API) for r in offline_fpl.requests}
        public = {
            "bootstrap-static/",
            "fixtures/",
            "event/16/live/",
            "team/set-piece-notes/",
        }
        squad, other = (my_team, picks) if signed_in else (picks, my_team)
        if setup != "no-entry":
            public |= {"entry/90000001/", squad}
            if setup != "no-league":
                public |= {"leagues-classic/80000001/standings/", *histories}
        assert public <= requested
        assert other not in requested
        if setup == "no-entry":
            assert not [u for u in requested if u.startswith(("entry/", "my-team/"))]
        if setup in ("no-entry", "no-league"):
            assert not [u for u in requested if u.startswith("leagues-classic/")]
            assert not [u for u in requested if u.endswith("/history/")]
        assert not [u for u in requested if u.startswith(AUTHORITY)]

        assert response.status_code == 200
        answered = {row["name"]: row for row in response.json()}
        outcomes = {
            name: (row["status"], datetime.fromisoformat(row["fetched_at"]))
            for name, row in answered.items()
            if name in of_everyone + of_the_entry + of_the_league
        }
        collected = dict.fromkeys(applying, ("ok", now))
        assert outcomes == collected | {"set-piece-notes": ("failed", before)}
        assert answered["set-piece-notes"]["detail"]
        # In the form, and with all the rows, of the list of collections.
        assert response.json() == client.get("/api/sync/collectors").json()

        if during_a_check:
            # The next check tries what failed, and nothing else.
            offline_fpl.requests.clear()
            run()
            assert {str(r.url) for r in offline_fpl.requests} <= {notes}


@pytest.mark.parametrize("collected_before", [False, True], ids=["new", "collected"])
@pytest.mark.parametrize(
    ("moment", "sign_in", "cannot"),
    [
        ("nothing-stored", "working", {"live-points", "my-team"}),
        ("before-first-deadline", "working", {"live-points"}),
        ("before-first-deadline", "public", {"live-points", "my-team"}),
        ("before-first-deadline", "lapsed", {"live-points", "my-team"}),
        ("before-first-deadline", "no-key", {"live-points", "my-team"}),
        ("before-first-deadline", "wrong-key", {"live-points", "my-team"}),
        ("at-first-deadline", "lapsed", set()),
        ("before-last-deadline", "working", set()),
        ("at-last-deadline", "working", {"my-team"}),
        ("at-last-deadline", "lapsed", set()),
    ],
)
def test_a_pause_is_answered_as_paused_for_all_that_can_be_collected(
    request, monkeypatch, offline_fpl, fpl, moment, sign_in, cannot, collected_before
):
    # Before `app`, whose settings are read once.
    if sign_in != "no-key":
        key = "m" * 32 if sign_in == "wrong-key" else MASTER_KEY
        monkeypatch.setenv("PREMONITION_MASTER_KEY", key)
    app = request.getfixturevalue("app")
    session_factory = request.getfixturevalue("session_factory")

    events = fpl("bootstrap-static")["events"]
    first = datetime.fromisoformat(events[0]["deadline_time"])
    last = datetime.fromisoformat(events[-1]["deadline_time"])
    pause = timedelta(minutes=5)
    instant = timedelta(microseconds=1)
    # When FPL says it is updating the game. Before a deadline, the pause ends just
    # before it too.
    paused_at = {
        "nothing-stored": datetime(2026, 12, 23, 9, tzinfo=UTC),
        "before-first-deadline": first - pause - instant,
        "at-first-deadline": first,
        "before-last-deadline": last - pause - instant,
        "at-last-deadline": last,
    }[moment]
    now = paused_at
    app.dependency_overrides[current_time] = lambda: now
    app.dependency_overrides[get_clock] = lambda: lambda: now

    # Without stored gameweeks FPL says so to the first request, and otherwise once
    # they are collected.
    nothing_stored = moment == "nothing-stored"
    updating_path = "bootstrap-static/" if nothing_stored else "fixtures/"
    offline_fpl.answer(
        FPL_API + updating_path,
        httpx2.Response(503, json="The game is being updated."),
        httpx2.Response(200, json=fpl(updating_path.removesuffix("/"))),
    )
    for gameweek in (1, 16, 37, 38):
        offline_fpl.answer(
            f"{FPL_API}event/{gameweek}/live/",
            httpx2.Response(200, json=fpl("event-16-live")),
        )
        offline_fpl.answer(
            f"{FPL_API}entry/90000001/event/{gameweek}/picks/",
            httpx2.Response(200, json=fpl("entry-90000001-event-16-picks")),
        )
    offline_fpl.answer(
        FPL_API + "my-team/90000001/",
        httpx2.Response(200, json=fpl("my-team-90000001")),
    )
    offline_fpl.answer(
        f"{AUTHORITY}/token",
        httpx2.Response(
            200, json={"access_token": "made-up-new-token", "expires_in": 28800}
        ),
        method="POST",
    )
    standings = fpl("leagues-classic-80000001-standings")["standings"]["results"]
    for entry in [*(result["entry"] for result in standings), 90_000_001]:
        offline_fpl.answer(
            f"{FPL_API}entry/{entry}/history/",
            httpx2.Response(200, json=fpl("entry-90000001-history")),
        )

    names = (
        "bootstrap-static",
        "fixtures",
        "set-piece-notes",
        "live-points",
        "entry-leagues",
        "my-team",
        "league-standings",
        "rival-chips",
    )
    before = paused_at - timedelta(days=30) if collected_before else None
    if sign_in == "public":
        with session_factory.begin() as session:
            session.add(FplCredential(id=1, entry_id=90_000_001, updated_at=paused_at))
    else:
        # A token due for a refresh.
        connect(session_factory, datetime(2026, 1, 1, tzinfo=UTC))
    with session_factory.begin() as session:
        if sign_in == "lapsed":
            session.get_one(FplCredential, 1).lapsed_at = datetime(
                2026, 8, 1, tzinfo=UTC
            )
        if sign_in == "wrong-key":
            # The key the stored tokens are encrypted under.
            session.add(
                VaultKey(
                    id=1,
                    key_fingerprint=key_fingerprint(MASTER_KEY),
                    created_at=datetime(2026, 8, 1, tzinfo=UTC),
                )
            )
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
        if before:
            for name in names:
                session.add(
                    CollectorSnapshot(
                        name=name, fetched_at=before, status=CollectorStatus.OK
                    )
                )

    def outcomes(answer: list[dict[str, str]]) -> dict[str, tuple[object, ...]]:
        return {
            row["name"]: (
                row["status"],
                row["fetched_at"] and datetime.fromisoformat(row["fetched_at"]),
                row["detail"],
            )
            for row in answer
            if row["name"] in names
        }

    detail = "Syncing is paused while FPL updates the game."
    # What an earlier collection left of what cannot be collected stays as it was.
    untouched = dict.fromkeys(cannot, ("ok", before, None)) if before else {}
    paused = {
        name: ("paused", before, detail) for name in names if name not in cannot
    } | untouched
    if not nothing_stored:
        paused["bootstrap-static"] = ("ok", paused_at, None)

    clients: list[TestClient] = []
    with running(app, clients=clients) as run:

        def sync_now() -> dict[str, tuple[object, ...]]:
            response = clients[0].post("/api/sync")
            assert response.status_code == 200
            return outcomes(response.json())

        def listed() -> dict[str, tuple[object, ...]]:
            return outcomes(clients[0].get("/api/sync/collectors").json())

        assert sync_now() == paused

        offline_fpl.requests.clear()
        now = paused_at + timedelta(minutes=1)
        run()
        assert offline_fpl.requests == []
        assert listed() == paused

        # A sync of everything holds back the gameweeks too, though just collected.
        now = paused_at + pause - instant
        fetched_at = before if nothing_stored else paused_at
        assert sync_now() == paused | {
            "bootstrap-static": ("paused", fetched_at, detail)
        }
        assert offline_fpl.requests == []

        # The pause is over, however often a sync was asked for during it.
        now = paused_at + pause
        still_cannot = set() if nothing_stored else cannot
        collected = {
            name: ("ok", now, None) for name in names if name not in still_cannot
        }
        if before:
            collected |= dict.fromkeys(still_cannot, ("ok", before, None))
        assert sync_now() == collected


def test_collectors_are_empty_before_the_first_sync(client):
    response = client.get("/api/sync/collectors")
    assert response.status_code == 200
    assert response.json() == []


def test_collectors_list_by_name(client, session_factory):
    fetched = datetime(2026, 8, 1, tzinfo=UTC)
    with session_factory.begin() as session:
        session.add_all(
            [
                CollectorSnapshot(
                    name="fpl",
                    fetched_at=fetched,
                    expires_at=None,
                    status=CollectorStatus.OK,
                    detail=None,
                ),
                CollectorSnapshot(
                    name="elo",
                    fetched_at=None,
                    expires_at=None,
                    status=CollectorStatus.PAUSED,
                    detail="paused",
                ),
            ]
        )
    assert client.get("/api/sync/collectors").json() == [
        {
            "name": "elo",
            "fetched_at": None,
            "expires_at": None,
            "status": "paused",
            "detail": "paused",
        },
        {
            "name": "fpl",
            "fetched_at": "2026-08-01T00:00:00Z",
            "expires_at": None,
            "status": "ok",
            "detail": None,
        },
    ]
