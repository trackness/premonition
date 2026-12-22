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
from app.auth.vault import Vault, get_vault, key_fingerprint
from app.fpl.freshness import current_time
from app.leagues.selection import choose_league, store_entry_leagues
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
            credential = session.get_one(FplCredential, 1)
            credential.lapsed_at = credential.updated_at = now - timedelta(days=1)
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


@pytest.mark.parametrize("during_a_check", [False, True], ids=["alone", "during"])
@pytest.mark.parametrize(
    ("moment", "sign_in", "cannot", "collected_before"),
    [
        pytest.param(
            moment,
            sign_in,
            cannot,
            collected,
            id=f"{moment}-{sign_in}-{'collected' if collected else 'new'}",
        )
        for moment, sign_in, cannot in [
            ("gameweeks-refused", "working", {"live-points", "my-team"}),
            ("before-first-deadline", "working", {"live-points"}),
            ("before-first-deadline", "public", {"live-points", "my-team"}),
            ("before-first-deadline", "lapsed", {"live-points", "my-team"}),
            ("before-first-deadline", "no-key", {"live-points", "my-team"}),
            ("before-first-deadline", "wrong-key", {"live-points", "my-team"}),
            ("at-first-deadline", "lapsed", set()),
            ("before-last-deadline", "working", set()),
            ("at-last-deadline", "working", {"my-team"}),
            ("at-last-deadline", "lapsed", set()),
        ]
        for collected in (False, True)
        # An earlier sync has stored the gameweeks, so the live points and the team
        # could be collected: this case does not apply.
        if not (collected and moment == "gameweeks-refused")
    ],
)
def test_a_pause_is_answered_as_paused_for_all_that_can_be_collected(
    request,
    monkeypatch,
    offline_fpl,
    fpl,
    moment,
    sign_in,
    cannot,
    collected_before,
    during_a_check,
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
        "gameweeks-refused": datetime(2026, 12, 23, 9, tzinfo=UTC),
        "before-first-deadline": first - pause - instant,
        "at-first-deadline": first,
        "before-last-deadline": last - pause - instant,
        "at-last-deadline": last,
    }[moment]
    now = paused_at
    app.dependency_overrides[current_time] = lambda: now
    app.dependency_overrides[get_clock] = lambda: lambda: now

    for gameweek in range(1, 39):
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
    # When the entry was connected, and when whatever was collected before was.
    earlier = paused_at - timedelta(days=30)
    before = earlier if collected_before else None
    if sign_in == "public":
        with session_factory.begin() as session:
            session.add(FplCredential(id=1, entry_id=90_000_001, updated_at=earlier))
    else:
        # A token that has run out by the time FPL updates the game.
        connect(session_factory, earlier + timedelta(hours=8))
    with session_factory.begin() as session:
        session.get_one(FplCredential, 1).updated_at = earlier
        if sign_in in ("no-key", "wrong-key"):
            # The key the stored tokens are encrypted under.
            session.add(
                VaultKey(
                    id=1,
                    key_fingerprint=key_fingerprint(MASTER_KEY),
                    created_at=earlier,
                )
            )
    # Connecting an entry stores its leagues.
    connect_leagues(session_factory, fpl, earlier)

    if collected_before:
        now = earlier
        # A key that has since gone missing, or been changed, still worked then.
        if sign_in in ("no-key", "wrong-key"):
            app.dependency_overrides[get_vault] = lambda: Vault.from_secrets(
                [MASTER_KEY]
            )
        sync_once(app)
        app.dependency_overrides.pop(get_vault, None)
        now = paused_at
    if sign_in == "lapsed":
        with session_factory.begin() as session:
            credential = session.get_one(FplCredential, 1)
            credential.lapsed_at = credential.updated_at = earlier + timedelta(days=1)

    # Stored are the leagues, and after a sync at `earlier` all that it could collect.
    # Before the first deadline no gameweek is current, so there are no live points,
    # and only a sign-in gives a team, that of the next gameweek.
    stored = {"entry-leagues"}
    if collected_before:
        stored = set(names)
        if moment in ("before-first-deadline", "at-first-deadline"):
            stored -= {"live-points"}
            if sign_in == "public":
                stored -= {"my-team"}
    assert stored_rows(session_factory) == dict.fromkeys(stored, ("ok", earlier))

    # FPL says it is updating the game to the request for the gameweeks, or once they
    # are collected.
    gameweeks_refused = moment == "gameweeks-refused"
    updating_path = "bootstrap-static/" if gameweeks_refused else "fixtures/"
    offline_fpl.answer(
        FPL_API + updating_path,
        httpx2.Response(503, json="The game is being updated."),
        httpx2.Response(200, json=fpl(updating_path.removesuffix("/"))),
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
    fetched = {name: earlier if name in stored else None for name in names}
    untouched = dict.fromkeys(cannot & stored, ("ok", earlier, None))
    paused = {
        name: ("paused", fetched[name], detail) for name in names if name not in cannot
    } | untouched
    if not gameweeks_refused:
        paused["bootstrap-static"] = ("ok", paused_at, None)

    guard = watch_guard(app)
    finished = Queue()
    clients: list[TestClient] = []
    with running(app, finished, clients) as run:

        def answered(response: httpx2.Response) -> dict[str, tuple[object, ...]]:
            assert response.status_code == 200
            return outcomes(response.json())

        def sync_now() -> dict[str, tuple[object, ...]]:
            return answered(clients[0].post("/api/sync"))

        def listed() -> dict[str, tuple[object, ...]]:
            return outcomes(clients[0].get("/api/sync/collectors").json())

        # What a sync of everything leaves of the gameweeks during the pause.
        gameweeks = before if gameweeks_refused else paused_at
        held_back = {"bootstrap-static": ("paused", gameweeks, detail)}
        if during_a_check:
            # The check meets the 503: Sync Now, run after it, holds back all of it.
            first_answer = paused | held_back
            url = FPL_API + updating_path
            response = pressed_during_a_check(
                run, finished, clients[0], guard, offline_fpl, url
            )
            assert offline_fpl.requests == []
            assert answered(response) == first_answer
        else:
            first_answer = paused
            assert sync_now() == first_answer

        offline_fpl.requests.clear()
        now = paused_at + timedelta(minutes=1)
        run()
        assert offline_fpl.requests == []
        assert listed() == first_answer

        # A sync of everything holds back the gameweeks too, however fresh they are.
        now = paused_at + pause - instant
        assert sync_now() == paused | held_back
        assert offline_fpl.requests == []

        # The pause is over, however often a sync was asked for during it.
        now = paused_at + pause
        still_cannot = set() if gameweeks_refused else cannot
        collected = {
            name: ("ok", now, None) for name in names if name not in still_cannot
        } | dict.fromkeys(still_cannot & stored, ("ok", earlier, None))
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
