import copy
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Annotated

import httpx2
import pytest
from fastapi import APIRouter, Depends
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.auth.models import FplCredential
from app.db import SessionFactoryDep
from app.fpl.client import FplClientDep
from app.fpl.collector import EntryLeaguesCollector, SignalCollector
from app.fpl.freshness import Collection, current_time
from app.fpl.models import Gameweek
from app.leagues.models import League, Rival
from app.sync.models import CollectorSnapshot, CollectorStatus

ENTRY_URL = "https://fantasy.premierleague.com/api/entry/90000001/"

router = APIRouter()


@router.post("/test/collect/entry-leagues")
async def collect_entry_leagues(
    fpl: FplClientDep,
    session_factory: SessionFactoryDep,
    now: Annotated[datetime, Depends(current_time)],
) -> None:
    collector: SignalCollector = EntryLeaguesCollector(fpl, session_factory)
    await collector.collect(now)


@router.post("/test/collect/entry-leagues/refused")
async def collect_refused_entry_leagues(
    fpl: FplClientDep,
    session_factory: SessionFactoryDep,
    now: Annotated[datetime, Depends(current_time)],
) -> int | None:
    """The status a caller reads from the failure of a collection, if it fails."""
    try:
        await EntryLeaguesCollector(fpl, session_factory).collect(now)
    except httpx2.HTTPStatusError as error:
        return error.response.status_code
    return None


def test_the_leagues_are_the_private_classic_leagues_of_the_connected_entry(
    app, offline_fpl, fpl, session_factory
):
    entry = fpl("entry-90000001")
    classic = entry["leagues"]["classic"]
    private_ids = range(80_000_001, 80_000_017)
    private = [league for league in classic if league["id"] in private_ids]
    # A head-to-head league, private too.
    entry["leagues"]["h2h"] = [
        dict(private[0], id=80_000_099, name="Head to Head", scoring="h")
    ]
    only_public = copy.deepcopy(entry)
    only_public["leagues"]["classic"] = [
        league for league in classic if league["id"] not in private_ids
    ]
    offline_fpl.answer(
        ENTRY_URL,
        httpx2.Response(200, json=only_public),
        httpx2.Response(200, json=entry),
    )
    with session_factory.begin() as session:
        session.add(
            FplCredential(
                id=1,
                entry_id=90_000_001,
                updated_at=datetime(2026, 12, 20, 9, 0, tzinfo=UTC),
            )
        )

    now = datetime(2026, 12, 24, 8, 0, tzinfo=UTC)
    app.dependency_overrides[current_time] = lambda: now
    app.include_router(router)

    def stored(name, fetched_at, status=CollectorStatus.OK, detail=None):
        with session_factory.begin() as session:
            session.merge(
                CollectorSnapshot(
                    name=name,
                    fetched_at=fetched_at,
                    expires_at=None,
                    status=status,
                    detail=detail,
                )
            )

    def answer():
        body = client.get("/api/fpl/leagues").json()
        if "items" in body:
            body["items"] = sorted(body["items"], key=lambda item: item["id"])
        return body

    def collected(items, fetched_at, stale=False, note=None):
        return {
            "state": "ok",
            "items": items,
            "fetched_at": fetched_at,
            "stale": stale,
            "note": note,
            "cleared_league_name": None,
        }

    nothing = {
        "items": [],
        "fetched_at": None,
        "stale": False,
        "note": None,
        "cleared_league_name": None,
    }

    with TestClient(app) as client:
        assert answer() == {"state": "not_synced", **nothing}

        # Another collection's fetch and failure are not the leagues'.
        stored("bootstrap-static", now, CollectorStatus.FAILED)
        assert answer() == {"state": "not_collected", **nothing}

        client.post("/test/collect/entry-leagues").raise_for_status()
        assert answer() == collected([], "2026-12-24T08:00:00Z")

        stored("entry-leagues", now, CollectorStatus.FAILED)
        now = datetime(2026, 12, 24, 9, 0, tzinfo=UTC)
        client.post("/test/collect/entry-leagues").raise_for_status()
        items = [
            {
                "id": league["id"],
                "name": league["name"],
                "member_count": league["rank_count"],
                "entry_rank": league["entry_rank"],
                "selected": False,
            }
            for league in sorted(private, key=lambda league: league["id"])
        ]
        assert len(items) == 16
        assert answer() == collected(items, "2026-12-24T09:00:00Z")

        with session_factory.begin() as session:
            session.get_one(League, 80_000_002).selected = True
        items[1]["selected"] = True
        assert answer() == collected(items, "2026-12-24T09:00:00Z")

        with session_factory.begin() as session:
            session.add_all(
                Gameweek(
                    id=id,
                    name=f"Gameweek {id}",
                    deadline_time=deadline_time,
                    is_current=id == 17,
                    is_next=id == 18,
                    finished=id == 17,
                    data_checked=id == 17,
                )
                for id, deadline_time in [
                    (17, datetime(2026, 12, 19, 11, 0, tzinfo=UTC)),
                    (18, datetime(2026, 12, 26, 13, 30, tzinfo=UTC)),
                ]
            )

        second = timedelta(seconds=1)
        deadline = datetime(2026, 12, 26, 13, 30, tzinfo=UTC)
        window_start = deadline - timedelta(hours=2)
        day_before = datetime(2026, 12, 25, 9, 40, tzinfo=UTC)
        before_window = window_start - timedelta(minutes=1)
        # When the leagues were fetched, when they are asked for, and what is said.
        for fetched_at, asked_at, fetched_text, stale in [
            # A day before the next deadline the TTL is 1 hour.
            (
                day_before,
                day_before + timedelta(hours=1),
                "2026-12-25T09:40:00Z",
                False,
            ),
            (
                day_before,
                day_before + timedelta(hours=1) + second,
                "2026-12-25T09:40:00Z",
                True,
            ),
            # It is 5 minutes from two hours before the deadline, not earlier.
            (
                window_start - timedelta(minutes=30),
                window_start - second,
                "2026-12-26T11:00:00Z",
                False,
            ),
            (
                window_start - timedelta(minutes=30),
                window_start,
                "2026-12-26T11:00:00Z",
                True,
            ),
            (
                before_window,
                before_window + timedelta(minutes=5),
                "2026-12-26T11:29:00Z",
                False,
            ),
            (
                before_window,
                before_window + timedelta(minutes=5) + second,
                "2026-12-26T11:29:00Z",
                True,
            ),
            # The 5 minutes end at the deadline.
            (
                deadline - timedelta(minutes=6),
                deadline - second,
                "2026-12-26T13:24:00Z",
                True,
            ),
            (
                deadline - timedelta(minutes=6),
                deadline + second,
                "2026-12-26T13:24:00Z",
                False,
            ),
        ]:
            stored("entry-leagues", fetched_at)
            now = asked_at
            assert answer() == collected(items, fetched_text, stale), asked_at

        fetched_at = datetime(2026, 12, 24, 9, 0, tzinfo=UTC)
        now = fetched_at + timedelta(minutes=1)
        for status in (CollectorStatus.FAILED, CollectorStatus.PAUSED):
            stored(
                "entry-leagues",
                fetched_at,
                status,
                f"Client error '401 Unauthorized' for url '{ENTRY_URL}'",
            )
            assert answer() == collected(
                items,
                "2026-12-24T09:00:00Z",
                note="The last refresh from FPL failed.",
            ), status


def test_a_league_the_entry_has_left_is_gone_after_the_next_collection(
    app, offline_fpl, fpl, session_factory
):
    entry = fpl("entry-90000001")
    # Two of its private leagues are gone, and then all of them.
    fewer = copy.deepcopy(entry)
    fewer["leagues"]["classic"] = [
        league
        for league in entry["leagues"]["classic"]
        if league["id"] not in (80_000_001, 80_000_009)
    ]
    none_private = copy.deepcopy(entry)
    none_private["leagues"]["classic"] = [
        league
        for league in entry["leagues"]["classic"]
        if league["id"] not in range(80_000_001, 80_000_017)
    ]
    offline_fpl.answer(
        ENTRY_URL,
        httpx2.Response(200, json=entry),
        httpx2.Response(200, json=fewer),
        httpx2.Response(200, json=none_private),
    )
    with session_factory.begin() as session:
        session.add(
            FplCredential(
                id=1,
                entry_id=90_000_001,
                updated_at=datetime(2026, 12, 20, 9, 0, tzinfo=UTC),
            )
        )
    app.include_router(router)

    def collect_and_list():
        client.post("/test/collect/entry-leagues").raise_for_status()
        items = client.get("/api/fpl/leagues").json()["items"]
        return sorted(item["id"] for item in items)

    with TestClient(app) as client:
        collect_and_list()
        # Deleting a league's row deletes its rivals.
        with session_factory.begin() as session:
            session.add(
                Rival(
                    league_id=80_000_002,
                    entry_id=90_000_002,
                    player_name="Made-up Manager",
                    entry_name="Made-up Team",
                    rank=1,
                    total=900,
                    event_total=60,
                    pinned=True,
                    chips_used=[],
                    fetched_at=datetime(2026, 12, 23, 9, 0, tzinfo=UTC),
                )
            )

        remaining = [*range(80_000_002, 80_000_009), *range(80_000_010, 80_000_017)]
        assert collect_and_list() == remaining
        with session_factory() as session:
            assert session.scalars(select(Rival.league_id)).all() == [80_000_002]

        assert collect_and_list() == []


def test_the_only_private_league_of_the_entry_is_selected(
    app, offline_fpl, fpl, session_factory
):
    def entry_with_private(*ids):
        entry = fpl("entry-90000001")
        entry["leagues"]["classic"] = [
            league
            for league in entry["leagues"]["classic"]
            if league["id"] not in range(80_000_001, 80_000_017) or league["id"] in ids
        ]
        return httpx2.Response(200, json=entry)

    offline_fpl.answer(
        ENTRY_URL,
        entry_with_private(80_000_003, 80_000_011),
        entry_with_private(80_000_003),
        entry_with_private(80_000_003),
        entry_with_private(80_000_011),
        entry_with_private(),
        entry_with_private(80_000_003),
    )
    with session_factory.begin() as session:
        session.add(
            FplCredential(
                id=1,
                entry_id=90_000_001,
                updated_at=datetime(2026, 12, 20, 9, 0, tzinfo=UTC),
            )
        )
    app.include_router(router)

    every_row = set(Collection)
    # The standings and rival chips are those of the selected league: there are none
    # while no league is selected.
    other_rows = every_row - {Collection.LEAGUE_STANDINGS, Collection.RIVAL_CHIPS}

    def collect_and_look():
        """Collect over the rows there can be, and say what is selected and left."""
        with session_factory.begin() as session:
            selected = session.scalar(select(League.id).where(League.selected))
            for name in every_row if selected else other_rows:
                session.merge(
                    CollectorSnapshot(
                        name=name,
                        fetched_at=datetime(2026, 12, 23, 9, 0, tzinfo=UTC),
                        expires_at=None,
                        status=CollectorStatus.OK,
                        detail=None,
                    )
                )
        client.post("/test/collect/entry-leagues").raise_for_status()
        items = client.get("/api/fpl/leagues").json()["items"]
        with session_factory() as session:
            rows = set(session.scalars(select(CollectorSnapshot.name)))
        return sorted((item["id"], item["selected"]) for item in items), rows

    with TestClient(app) as client:
        assert collect_and_look() == (
            [(80_000_003, False), (80_000_011, False)],
            other_rows,
        )
        assert collect_and_look() == ([(80_000_003, True)], other_rows)
        # The same league again, then another in its place, then none.
        assert collect_and_look() == ([(80_000_003, True)], every_row)
        assert collect_and_look() == ([(80_000_011, True)], other_rows)
        assert collect_and_look() == ([], other_rows)
        # A league stored for the first time.
        assert collect_and_look() == ([(80_000_003, True)], other_rows)


def test_collecting_the_same_entry_again_keeps_the_selection_and_updates_the_leagues(
    app, offline_fpl, fpl, session_factory
):
    def league_in(round, id):
        """The name, member count and rank of league `id` at the `round`th sync."""
        return f"League {id} at sync {round}", 100 * round + id % 100, round + id % 100

    def entry_at(round, *ids):
        entry = fpl("entry-90000001")
        classic = entry["leagues"]["classic"]
        private = [league for league in classic if league["id"] in ids]
        for league in private:
            name, rank_count, entry_rank = league_in(round, league["id"])
            league.update(name=name, rank_count=rank_count, entry_rank=entry_rank)
        entry["leagues"]["classic"] = private + [
            league for league in classic if league["league_type"] == "s"
        ]
        return httpx2.Response(200, json=entry)

    joined = (80_000_003, 80_000_005, 80_000_011)
    offline_fpl.answer(
        ENTRY_URL,
        entry_at(1, 80_000_003),
        entry_at(2, *joined),
        entry_at(3, *joined),
    )
    with session_factory.begin() as session:
        session.add(
            FplCredential(
                id=1,
                entry_id=90_000_001,
                updated_at=datetime(2026, 12, 20, 9, 0, tzinfo=UTC),
            )
        )
    app.include_router(router)

    def every_collection_is_fetched():
        with session_factory.begin() as session:
            for name in Collection:
                session.merge(
                    CollectorSnapshot(
                        name=name,
                        fetched_at=datetime(2026, 12, 23, 9, 0, tzinfo=UTC),
                        expires_at=None,
                        status=CollectorStatus.OK,
                        detail=None,
                    )
                )

    def collect_and_look():
        client.post("/test/collect/entry-leagues").raise_for_status()
        items = client.get("/api/fpl/leagues").json()["items"]
        with session_factory() as session:
            rows = set(session.scalars(select(CollectorSnapshot.name)))
        return sorted(
            (
                item["id"],
                item["name"],
                item["member_count"],
                item["entry_rank"],
                item["selected"],
            )
            for item in items
        ), rows

    def leagues_at(round, selected):
        return [(id, *league_in(round, id), id == selected) for id in joined]

    with TestClient(app) as client:
        client.post("/test/collect/entry-leagues").raise_for_status()
        every_collection_is_fetched()
        # The only league was selected without a choice, and stays so among more.
        assert collect_and_look() == (leagues_at(2, 80_000_003), set(Collection))

        client.put("/api/fpl/leagues/80000011/selected").raise_for_status()
        every_collection_is_fetched()
        # Deleting a league's row deletes its rivals.
        with session_factory.begin() as session:
            session.add(
                Rival(
                    league_id=80_000_011,
                    entry_id=90_000_002,
                    player_name="Made-up Manager",
                    entry_name="Made-up Team",
                    rank=1,
                    total=900,
                    event_total=60,
                    pinned=True,
                    chips_used=[],
                    fetched_at=datetime(2026, 12, 23, 9, 0, tzinfo=UTC),
                )
            )
        assert collect_and_look() == (leagues_at(3, 80_000_011), set(Collection))
        with session_factory() as session:
            assert session.scalars(select(Rival.league_id)).all() == [80_000_011]


def test_leaving_the_selected_league_clears_the_selection_and_names_it_until_a_choice(
    app, offline_fpl, fpl, session_factory
):
    names = {
        league["id"]: league["name"]
        for league in fpl("entry-90000001")["leagues"]["classic"]
    }

    def entry_with_private(*ids):
        entry = fpl("entry-90000001")
        entry["leagues"]["classic"] = [
            league
            for league in entry["leagues"]["classic"]
            if league["league_type"] == "s" or league["id"] in ids
        ]
        return httpx2.Response(200, json=entry)

    offline_fpl.answer(
        ENTRY_URL,
        *(
            entry_with_private(*ids)
            for ids in [
                (80_000_003, 80_000_005, 80_000_011),
                (80_000_003, 80_000_005),
                (80_000_003, 80_000_011),
                (80_000_003, 80_000_009),
                (80_000_003,),
                (80_000_011,),
                (80_000_009,),
                (80_000_003, 80_000_009),
                (),
            ]
        ),
    )
    with session_factory.begin() as session:
        session.add(
            FplCredential(
                id=1,
                entry_id=90_000_001,
                updated_at=datetime(2026, 12, 20, 9, 0, tzinfo=UTC),
            )
        )
    app.include_router(router)

    every_row = set(Collection)
    # The standings and rival chips are those of the selected league: there are none
    # while no league is selected.
    other_rows = every_row - {Collection.LEAGUE_STANDINGS, Collection.RIVAL_CHIPS}

    def after(method, url):
        """Send over the rows there can be, and say what is selected, named and left."""
        with session_factory.begin() as session:
            selected = session.scalar(select(League.id).where(League.selected))
            for name in every_row if selected else other_rows:
                session.merge(
                    CollectorSnapshot(
                        name=name,
                        fetched_at=datetime(2026, 12, 23, 9, 0, tzinfo=UTC),
                        expires_at=None,
                        status=CollectorStatus.OK,
                        detail=None,
                    )
                )
        status = client.request(method, url).status_code
        answer = client.get("/api/fpl/leagues").json()
        with session_factory() as session:
            rows = set(session.scalars(select(CollectorSnapshot.name)))
        return (
            status == 404,
            sorted(item["id"] for item in answer["items"] if item["selected"]),
            answer.get("cleared_league_name", "no such field"),
            rows,
        )

    def collect():
        return after("POST", "/test/collect/entry-leagues")

    def choose(league_id):
        return after("PUT", f"/api/fpl/leagues/{league_id}/selected")

    with TestClient(app) as client:
        collect()
        choose(80_000_005)
        # A league that was not selected is left: there is nothing to tell.
        assert collect() == (False, [80_000_005], None, every_row)
        # The selected one is left and two remain.
        left = names[80_000_005]
        assert collect() == (False, [], left, other_rows)
        # Further collections keep the name, also when another league is left.
        assert collect() == (False, [], left, other_rows)
        # The only one left is selected without a choice, which keeps the name.
        assert collect() == (False, [80_000_003], left, other_rows)
        # A league that is not listed is no choice.
        assert choose(80_000_017) == (True, [80_000_003], left, every_row)
        # Choosing the league that is selected already clears the name.
        assert choose(80_000_003) == (False, [80_000_003], None, every_row)
        # The selected one is left and one remains.
        assert collect() == (False, [80_000_011], names[80_000_003], other_rows)
        # So is that one, before the user has chosen: the later one is named.
        assert collect() == (False, [80_000_009], names[80_000_011], other_rows)
        # Another is selected, and the name stays until the user's choice.
        assert collect() == (False, [80_000_009], names[80_000_011], every_row)
        assert choose(80_000_003) == (False, [80_000_003], None, other_rows)
        # The selected one is left and none remains.
        assert collect() == (False, [], names[80_000_003], other_rows)


def test_an_answer_of_fpl_that_refuses_the_entry_fails_the_collection_with_its_status(
    app, offline_fpl, fpl, session_factory
):
    offline_fpl.answer(
        ENTRY_URL,
        httpx2.Response(200, json=fpl("entry-90000001")),
        httpx2.Response(404, json={"detail": "No Entry matches the given query."}),
        httpx2.Response(403),
    )
    with session_factory.begin() as session:
        session.add(
            FplCredential(
                id=1,
                entry_id=90_000_001,
                updated_at=datetime(2026, 12, 20, 9, 0, tzinfo=UTC),
            )
        )
    now = datetime(2026, 12, 24, 9, 0, tzinfo=UTC)
    app.dependency_overrides[current_time] = lambda: now
    app.include_router(router)

    with TestClient(app, raise_server_exceptions=False) as client:
        client.post("/test/collect/entry-leagues").raise_for_status()
        client.put("/api/fpl/leagues/80000002/selected").raise_for_status()
        stored = client.get("/api/fpl/leagues").json()

        now = datetime(2026, 12, 24, 9, 1, tzinfo=UTC)
        for status in (404, 403):
            response = client.post("/test/collect/entry-leagues/refused")
            assert response.json() == status
            assert client.get("/api/fpl/leagues").json() == stored


def connect_another_entry(session, credential):
    credential.entry_id = 90_000_002


def clear_the_entry(session, credential):
    credential.entry_id = None


def delete_the_credential(session, credential):
    session.delete(credential)


def connect_the_same_entry_again(session, credential):
    credential.updated_at = datetime(2026, 12, 24, 8, 30, tzinfo=UTC)


@pytest.mark.parametrize(
    ("change", "while_fpl_answers", "stores"),
    [
        (connect_another_entry, True, False),
        (clear_the_entry, True, False),
        (delete_the_credential, True, False),
        (connect_the_same_entry_again, True, True),
        (clear_the_entry, False, False),
        (delete_the_credential, False, False),
    ],
    ids=[
        "replaced-during-the-answer",
        "disconnected-during-the-answer",
        "credential-gone-during-the-answer",
        "same-entry-during-the-answer",
        "no-entry",
        "no-credential",
    ],
)
def test_the_leagues_are_stored_only_for_the_entry_that_is_still_connected(
    app, offline_fpl, fpl, session_factory, change, while_fpl_answers, stores
):
    # Since the last collection the entry has left league 80000002, the selected one,
    # and the others have been renamed.
    later = fpl("entry-90000001")
    later["leagues"]["classic"] = [
        dict(league, name=f"Renamed {league['id']}")
        for league in later["leagues"]["classic"]
        if league["id"] != 80_000_002
    ]
    offline_fpl.answer(
        ENTRY_URL,
        httpx2.Response(200, json=fpl("entry-90000001")),
        httpx2.Response(200, json=later),
    )
    with session_factory.begin() as session:
        session.add(
            FplCredential(
                id=1,
                entry_id=90_000_001,
                updated_at=datetime(2026, 12, 20, 9, 0, tzinfo=UTC),
            )
        )
    now = datetime(2026, 12, 24, 8, 0, tzinfo=UTC)
    app.dependency_overrides[current_time] = lambda: now
    app.include_router(router)

    def change_the_connection():
        with session_factory.begin() as session:
            change(session, session.get_one(FplCredential, 1))

    def stored():
        """The leagues, the selection, the league named as left, and the rows."""
        with session_factory() as session:
            leagues = session.execute(
                select(
                    League.id,
                    League.name,
                    League.member_count,
                    League.entry_rank,
                    League.selected,
                ).order_by(League.id)
            ).all()
            left = session.scalar(select(FplCredential.cleared_league_name))
            rows = session.execute(
                select(
                    CollectorSnapshot.name,
                    CollectorSnapshot.fetched_at,
                    CollectorSnapshot.expires_at,
                    CollectorSnapshot.status,
                ).order_by(CollectorSnapshot.name)
            ).all()
        return leagues, left, rows

    with TestClient(app) as client:
        client.post("/test/collect/entry-leagues").raise_for_status()
        client.put("/api/fpl/leagues/80000002/selected").raise_for_status()
        # The selected league's standings, which leaving it would delete.
        with session_factory.begin() as session:
            session.add(
                CollectorSnapshot(
                    name=Collection.LEAGUE_STANDINGS,
                    fetched_at=now,
                    expires_at=None,
                    status=CollectorStatus.OK,
                    detail=None,
                )
            )

        now = datetime(2026, 12, 24, 9, 0, tzinfo=UTC)
        requested = len(offline_fpl.requests)
        if while_fpl_answers:
            hold = offline_fpl.hold(ENTRY_URL)
            with ThreadPoolExecutor() as threads:
                try:
                    collecting = threads.submit(
                        client.post, "/test/collect/entry-leagues"
                    )
                    assert hold.arrived.wait(5)
                    # No transaction is held meanwhile: this one can write.
                    change_the_connection()
                    before = stored()
                finally:
                    hold.release()
                collecting.result().raise_for_status()
        else:
            change_the_connection()
            before = stored()
            client.post("/test/collect/entry-leagues").raise_for_status()
            assert offline_fpl.requests[requested:] == []

        if stores:
            answer = client.get("/api/fpl/leagues").json()
            assert answer["fetched_at"] == "2026-12-24T09:00:00Z"
            assert {item["name"] for item in answer["items"]} == {
                f"Renamed {id}"
                for id in range(80_000_001, 80_000_017)
                if id != 80_000_002
            }
        else:
            assert stored() == before
