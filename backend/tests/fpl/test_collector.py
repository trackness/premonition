import copy
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

import httpx2
import pytest
from fastapi import APIRouter, Depends
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update

from app.auth.keep_alive import RefreshLockDep
from app.auth.models import FplCredential, VaultKey
from app.auth.vault import Vault, VaultDep, key_fingerprint
from app.db import SessionFactoryDep
from app.domain.rules.season_2026_27 import Chip
from app.fpl.client import FplClientDep
from app.fpl.collector import (
    BootstrapStaticCollector,
    EntryLeaguesCollector,
    FixturesCollector,
    LeagueStandingsCollector,
    LivePointsCollector,
    MyTeamCollector,
    RivalChipsCollector,
    SetPieceNotesCollector,
    SignalCollector,
)
from app.fpl.freshness import Collection, current_time
from app.fpl.models import (
    Fixture,
    Gameweek,
    Player,
    PlayerPoints,
    SetPieceNote,
    SquadSnapshot,
    SquadSource,
    Team,
)
from app.leagues.models import League, LeagueType, Rival
from app.leagues.selection import choose_league
from app.sync.models import CollectorSnapshot, CollectorStatus

BOOTSTRAP_URL = "https://fantasy.premierleague.com/api/bootstrap-static/"

router = APIRouter()


@router.post("/test/collect/bootstrap-static")
async def collect_bootstrap_static(
    fpl: FplClientDep,
    session_factory: SessionFactoryDep,
    now: Annotated[datetime, Depends(current_time)],
) -> None:
    collector: SignalCollector = BootstrapStaticCollector(fpl, session_factory)
    await collector.collect(now)


def fpl_time(text: str | None) -> datetime | None:
    return None if text is None else datetime.fromisoformat(text)


def in_bootstrap(data: Any) -> dict[str, list[tuple[Any, ...]]]:
    """What `data`, an answer of `bootstrap-static/`, says of what is stored."""
    return {
        "gameweeks": sorted(
            (
                event["id"],
                event["name"],
                fpl_time(event["deadline_time"]),
                event["is_current"],
                event["is_next"],
                event["finished"],
                event["data_checked"],
            )
            for event in data["events"]
        ),
        "clubs": sorted(
            (team["id"], team["name"], team["short_name"]) for team in data["teams"]
        ),
        "players": sorted(
            (
                element["id"],
                element["team"],
                element["element_type"],
                element["web_name"],
                element["now_cost"],
                element["status"],
                element["news"],
                fpl_time(element["news_added"]),
                element["yellow_cards"],
            )
            for element in data["elements"]
        ),
    }


def in_database(session_factory) -> dict[str, list[tuple[Any, ...]]]:
    columns = {
        "gameweeks": (
            Gameweek.id,
            Gameweek.name,
            Gameweek.deadline_time,
            Gameweek.is_current,
            Gameweek.is_next,
            Gameweek.finished,
            Gameweek.data_checked,
        ),
        "clubs": (Team.id, Team.name, Team.short_name),
        "players": (
            Player.id,
            Player.team_id,
            Player.position,
            Player.web_name,
            Player.now_cost,
            Player.status,
            Player.news,
            Player.news_added,
            Player.yellow_cards,
        ),
    }
    with session_factory() as session:
        return {
            name: [
                tuple(row)
                for row in session.execute(select(*selected).order_by(selected[0]))
            ]
            for name, selected in columns.items()
        }


def collected(
    session_factory, name: str = "bootstrap-static"
) -> tuple[datetime | None, CollectorStatus]:
    with session_factory() as session:
        snapshot = session.get_one(CollectorSnapshot, name)
        return snapshot.fetched_at, snapshot.status


def test_bootstrap_static_is_stored_and_replaces_the_earlier_collection(
    app, offline_fpl, fpl, session_factory
):
    # Gameweek 17's deadline has passed, but FPL still flags 16 as current and 17 as
    # next.
    first = fpl("bootstrap-static")
    second = copy.deepcopy(first)

    events = {event["id"]: event for event in second["events"]}
    events[16].update(finished=True, is_current=False, is_previous=True)
    events[15].update(is_previous=False)
    events[17].update(is_next=False, is_current=True)
    events[18].update(is_next=True, deadline_time="2026-12-29T18:30:00Z")
    second["teams"][0].update(name="Renamed Club", short_name="REN")

    injured = next(e for e in second["elements"] if e["news_added"] is None)
    injured.update(
        now_cost=injured["now_cost"] - 1,
        status="i",
        news="Hamstring injury - Unknown return date",
        news_added="2026-12-26T12:00:05.753960Z",
        yellow_cards=injured["yellow_cards"] + 1,
    )
    recovered = next(e for e in second["elements"] if e["news"])
    recovered.update(status="a", news="")
    moved = second["elements"][-1]
    moved.update(
        team=second["teams"][0]["id"],
        web_name="Renamed Player",
        # A new season can give an ID to a player of another position.
        element_type=moved["element_type"] % 4 + 1,
    )
    signing = dict(
        second["elements"][0],
        id=max(e["id"] for e in second["elements"]) + 1,
        web_name="New Signing",
        news="",
        news_added=None,
    )
    second["elements"].append(signing)

    offline_fpl.answer(
        BOOTSTRAP_URL,
        httpx2.Response(200, json=first),
        httpx2.Response(200, json=second),
    )
    first_time = datetime(2026, 12, 26, 11, 5, tzinfo=UTC)
    second_time = datetime(2026, 12, 26, 12, 30, tzinfo=UTC)
    now = first_time
    app.dependency_overrides[current_time] = lambda: now
    app.include_router(router)

    with TestClient(app) as client:
        client.post("/test/collect/bootstrap-static").raise_for_status()
        assert in_database(session_factory) == in_bootstrap(first)
        assert collected(session_factory) == (first_time, CollectorStatus.OK)

        # Rows of other tables refer to the collected ones.
        player = first["elements"][0]["id"]
        with session_factory.begin() as session:
            session.add(PlayerPoints(player_id=player, gameweek_id=16, total_points=2))

        now = second_time
        client.post("/test/collect/bootstrap-static").raise_for_status()

    assert in_database(session_factory) == in_bootstrap(second)
    assert collected(session_factory) == (second_time, CollectorStatus.OK)
    with session_factory() as session:
        assert session.get(PlayerPoints, (player, 16)) is not None


@router.post("/test/collect/fixtures")
async def collect_fixtures(
    fpl: FplClientDep,
    session_factory: SessionFactoryDep,
    now: Annotated[datetime, Depends(current_time)],
) -> None:
    collector: SignalCollector = FixturesCollector(fpl, session_factory)
    await collector.collect(now)


def in_fixtures(data: Any) -> list[tuple[Any, ...]]:
    """What `data`, an answer of `fixtures/`, says of what is stored."""
    return sorted(
        (
            fixture["id"],
            fixture["event"],
            fixture["team_h"],
            fixture["team_a"],
            fpl_time(fixture["kickoff_time"]),
            # FPL sends null while a fixture has no kick-off time.
            bool(fixture["started"]),
            fixture["finished_provisional"],
            fixture["finished"],
        )
        for fixture in data
    )


def fixtures_in_database(session_factory) -> list[tuple[Any, ...]]:
    query = select(
        Fixture.id,
        Fixture.gameweek_id,
        Fixture.team_h_id,
        Fixture.team_a_id,
        Fixture.kickoff_time,
        Fixture.started,
        Fixture.finished_provisional,
        Fixture.finished,
    ).order_by(Fixture.id)
    with session_factory() as session:
        return [tuple(row) for row in session.execute(query)]


# What FPL sends for a fixture it has not scheduled.
UNSCHEDULED = {"event": None, "kickoff_time": None, "started": None}


def test_fixtures_are_stored_and_replace_the_earlier_collection(
    app, offline_fpl, fpl, session_factory
):
    first = fpl("fixtures")
    second = copy.deepcopy(first)

    # Indexes into both answers.
    gameweek_17 = [i for i, fixture in enumerate(first) if fixture["event"] == 17]
    kicked_off, postponed, rearranged = sorted(
        gameweek_17, key=lambda i: first[i]["kickoff_time"]
    )[:3]
    confirmed = next(
        i
        for i, fixture in enumerate(first)
        if fixture["finished_provisional"] and not fixture["finished"]
    )

    first[rearranged].update(UNSCHEDULED)
    second[rearranged].update(event=18, kickoff_time="2026-12-29T19:45:00Z")
    second[postponed].update(UNSCHEDULED)
    second[kicked_off].update(started=True, minutes=30)
    second[confirmed].update(finished=True)
    # A new season can give an ID to another pairing.
    second[0].update(team_h=first[0]["team_a"], team_a=first[0]["team_h"])
    second.append(
        dict(
            second[rearranged],
            id=max(fixture["id"] for fixture in second) + 1,
            team_h=first[0]["team_h"],
            team_a=first[0]["team_a"],
        )
    )

    offline_fpl.answer(
        "https://fantasy.premierleague.com/api/fixtures/",
        httpx2.Response(200, json=first),
        httpx2.Response(200, json=second),
    )
    first_time = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)
    second_time = datetime(2026, 12, 26, 13, 0, tzinfo=UTC)
    now = first_time
    app.dependency_overrides[current_time] = lambda: now
    app.include_router(router)

    with TestClient(app) as client:
        # Fixtures refer to the gameweeks and clubs.
        client.post("/test/collect/bootstrap-static").raise_for_status()
        client.post("/test/collect/fixtures").raise_for_status()
        assert fixtures_in_database(session_factory) == in_fixtures(first)
        assert collected(session_factory, "fixtures") == (
            first_time,
            CollectorStatus.OK,
        )

        now = second_time
        client.post("/test/collect/fixtures").raise_for_status()

    assert fixtures_in_database(session_factory) == in_fixtures(second)
    assert collected(session_factory, "fixtures") == (second_time, CollectorStatus.OK)


@router.post("/test/collect/live-points")
async def collect_live_points(
    fpl: FplClientDep,
    session_factory: SessionFactoryDep,
    now: Annotated[datetime, Depends(current_time)],
) -> None:
    collector: SignalCollector = LivePointsCollector(fpl, session_factory)
    await collector.collect(now)


def in_live(gameweek: int, data: Any) -> set[tuple[int, int, int]]:
    """What `data`, the live answer of `gameweek`, says of what is stored."""
    return {
        (element["id"], gameweek, element["stats"]["total_points"])
        for element in data["elements"]
    }


def points_in_database(session_factory) -> set[tuple[int, int, int]]:
    query = select(
        PlayerPoints.player_id, PlayerPoints.gameweek_id, PlayerPoints.total_points
    )
    with session_factory() as session:
        return {tuple(row) for row in session.execute(query)}


def award(element: Any, identifier: str, points: int) -> None:
    """Change the points of `element`, an entry of a live answer, as FPL does."""
    # A bonus is counted in points, a red card or an own goal once.
    value = points if identifier == "bonus" else 1
    element["stats"][identifier] += value
    element["stats"]["total_points"] += points
    element["explain"][0]["stats"].append(
        {
            "identifier": identifier,
            "points": points,
            "value": value,
            "points_modification": 0,
        }
    )


def test_live_points_of_the_current_gameweek_are_stored_and_replaced(
    app, offline_fpl, fpl, session_factory
):
    first = fpl("event-16-live")
    second = copy.deepcopy(first)
    # Indexes into both answers.
    played = [i for i, e in enumerate(first["elements"]) if e["stats"]["played"]]
    scorer = next(
        i for i in played if first["elements"][i]["stats"]["total_points"] > 3
    )
    winner, sent_off = [i for i in played if i != scorer][:2]
    award(second["elements"][winner], "bonus", 3)
    award(second["elements"][sent_off], "red_cards", -3)
    award(second["elements"][scorer], "own_goals", -2)
    # Gameweek 17 as its deadline passes: nobody has played.
    club = {e["id"]: e["team"] for e in fpl("bootstrap-static")["elements"]}
    fixture_of = {
        team: fixture["id"]
        for fixture in fpl("fixtures")
        if fixture["event"] == 17
        for team in (fixture["team_h"], fixture["team_a"])
    }
    idle = next(e["stats"] for e in first["elements"] if not e["stats"]["played"])
    no_minutes = {
        "identifier": "minutes",
        "points": 0,
        "value": 0,
        "points_modification": 0,
    }
    unplayed = copy.deepcopy(first)
    for element in unplayed["elements"]:
        element["stats"] = dict(idle)
        element["explain"] = [
            {
                "fixture": fixture_of[club[element["id"]]],
                "stats": [no_minutes],
            }
        ]

    live_16 = "https://fantasy.premierleague.com/api/event/16/live/"
    live_17 = "https://fantasy.premierleague.com/api/event/17/live/"
    offline_fpl.answer(
        live_16,
        httpx2.Response(200, json=first),
        httpx2.Response(200, json=second),
    )
    offline_fpl.answer(
        live_17,
        httpx2.Response(200, json=unplayed),
        httpx2.Response(404, json={"detail": "No Event matches the given query."}),
    )
    before_the_season = datetime(2026, 8, 21, 17, 29, 59, tzinfo=UTC)
    during_16 = datetime(2026, 12, 20, 23, 0, tzinfo=UTC)
    before_deadline_17 = datetime(2026, 12, 26, 10, 59, 59, tzinfo=UTC)
    # FPL's flags, as stored, still call gameweek 16 current.
    deadline_17 = datetime(2026, 12, 26, 11, 0, tzinfo=UTC)
    now = before_the_season
    app.dependency_overrides[current_time] = lambda: now
    app.include_router(router)

    with TestClient(app) as client:
        # Points refer to the gameweeks and players.
        client.post("/test/collect/bootstrap-static").raise_for_status()
        client.post("/test/collect/live-points").raise_for_status()
        assert not [r for r in offline_fpl.requests if "/live/" in str(r.url)]
        assert points_in_database(session_factory) == set()

        now = during_16
        client.post("/test/collect/live-points").raise_for_status()
        assert points_in_database(session_factory) == in_live(16, first)
        assert collected(session_factory, "live-points") == (
            during_16,
            CollectorStatus.OK,
        )

        now = before_deadline_17
        client.post("/test/collect/live-points").raise_for_status()
        assert points_in_database(session_factory) == in_live(16, second)
        assert collected(session_factory, "live-points") == (
            before_deadline_17,
            CollectorStatus.OK,
        )

        now = deadline_17
        client.post("/test/collect/live-points").raise_for_status()
        both = in_live(16, second) | in_live(17, unplayed)
        assert points_in_database(session_factory) == both

        now = datetime(2026, 12, 26, 11, 5, tzinfo=UTC)
        assert client.post("/test/collect/live-points").status_code == 502

    assert points_in_database(session_factory) == both
    assert collected(session_factory, "live-points") == (
        deadline_17,
        CollectorStatus.OK,
    )


def test_live_points_of_a_player_not_yet_stored_wait_for_bootstrap_static(
    app, offline_fpl, fpl, session_factory
):
    before = fpl("bootstrap-static")
    live = fpl("event-16-live")

    # FPL adds a player under the next ID, and lists him in the running gameweek's
    # live answer before he has played. He is like a recorded player of the same
    # club who has not played at all.
    entry_of = {e["id"]: e for e in live["elements"]}
    unused = next(
        e
        for e in before["elements"]
        if e["status"] == "a"
        and not e["minutes"]
        and not entry_of[e["id"]]["stats"]["minutes"]
    )
    added = max(e["id"] for e in before["elements"]) + 1
    player = unused | {
        "id": added,
        "code": 9_999_999,
        "opta_code": "p9999999",
        "photo": "9999999.jpg",
        "first_name": f"First{added}",
        "second_name": f"Second{added}",
        "web_name": f"Player{added}",
        "team_join_date": "2026-12-18",
        "cost_change_start": 0,
        "cost_change_start_fall": 0,
        "transfers_in": 0,
        "transfers_in_event": 0,
        "transfers_out": 0,
        "transfers_out_event": 0,
    }
    after = before | {"elements": [*before["elements"], player]}
    listing_him = live | {
        "elements": [*live["elements"], entry_of[unused["id"]] | {"id": added}]
    }

    offline_fpl.answer(
        BOOTSTRAP_URL,
        httpx2.Response(200, json=before),
        httpx2.Response(200, json=after),
    )
    offline_fpl.answer(
        "https://fantasy.premierleague.com/api/event/16/live/",
        httpx2.Response(200, json=listing_him),
    )
    first_time = datetime(2026, 12, 20, 23, 0, tzinfo=UTC)
    second_time = datetime(2026, 12, 21, 9, 0, tzinfo=UTC)
    now = first_time
    app.dependency_overrides[current_time] = lambda: now
    app.include_router(router)

    # A failure of the collector is to show as the answer's status.
    with TestClient(app, raise_server_exceptions=False) as client:
        client.post("/test/collect/bootstrap-static").raise_for_status()
        assert client.post("/test/collect/live-points").status_code == 200
        assert points_in_database(session_factory) == in_live(16, live)
        assert collected(session_factory, "live-points") == (
            first_time,
            CollectorStatus.OK,
        )
        with session_factory() as session:
            assert session.get(Player, added) is None

        now = second_time
        client.post("/test/collect/bootstrap-static").raise_for_status()
        client.post("/test/collect/live-points").raise_for_status()

    assert points_in_database(session_factory) == in_live(16, listing_him)
    assert collected(session_factory, "live-points") == (
        second_time,
        CollectorStatus.OK,
    )


ENTRY_URL = "https://fantasy.premierleague.com/api/entry/90000001/"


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


@router.post("/test/collect/my-team")
async def collect_my_team(
    fpl: FplClientDep,
    session_factory: SessionFactoryDep,
    vault: VaultDep,
    lock: RefreshLockDep,
    now: Annotated[datetime, Depends(current_time)],
) -> None:
    collector: SignalCollector = MyTeamCollector(fpl, session_factory, vault, lock)
    await collector.collect(now)


MASTER_KEY = "k" * 32
AUTHORITY = "https://account.premierleague.com/as"
MY_TEAM_URL = "https://fantasy.premierleague.com/api/my-team/90000001/"


@pytest.fixture
def master_key(monkeypatch):
    """The app starts under `MASTER_KEY`: request this before `app`."""
    monkeypatch.setenv("PREMONITION_MASTER_KEY", MASTER_KEY)


def connect(session_factory, expires_at: datetime) -> None:
    """Store the sign-in of entry 90000001."""
    vault = Vault.from_secrets([MASTER_KEY])
    with session_factory.begin() as session:
        session.add(
            FplCredential(
                id=1,
                entry_id=90_000_001,
                oidc_authority=AUTHORITY,
                oidc_client_id="made-up-client",
                access_token=vault.encrypt("made-up-access-token"),
                refresh_token=vault.encrypt("made-up-refresh-token"),
                expires_at=expires_at,
                updated_at=datetime(2026, 12, 26, 2, 0, tzinfo=UTC),
            )
        )


def in_picks(data: Any) -> list[dict[str, Any]]:
    """What `data`, an answer of `my-team/{id}/`, says of the stored picks."""
    return sorted(
        (
            {
                "element": pick["element"],
                "slot": pick["position"],
                "purchase_price": pick["purchase_price"],
                "selling_price": pick["selling_price"],
                "is_captain": pick["is_captain"],
                "is_vice_captain": pick["is_vice_captain"],
            }
            for pick in data["picks"]
        ),
        key=lambda pick: pick["slot"],
    )


def latest_squad(session_factory) -> SquadSnapshot | None:
    query = select(SquadSnapshot).order_by(
        SquadSnapshot.fetched_at.desc(), SquadSnapshot.id.desc()
    )
    with session_factory() as session:
        return session.scalars(query.limit(1)).first()


def test_my_team_is_stored_as_the_pending_squad_of_the_next_gameweek(
    master_key, app, offline_fpl, fpl, session_factory
):
    base = fpl("my-team-90000001")

    # The same squad, listed in another order, with a field more and one less.
    same = copy.deepcopy(base)
    same["picks"].reverse()
    for pick in same["picks"]:
        del pick["multiplier"]
        pick["made_up_field"] = 1
    same["transfers"]["made_up_field"] = 1
    same["made_up_field"] = {}

    # Prices move, and FPL recalculates what the players sell for: one rose two
    # tenths, one fell one.
    repriced = copy.deepcopy(base)
    by_element = {pick["element"]: pick for pick in repriced["picks"]}
    by_element[90040]["selling_price"] = 78
    by_element[90155]["selling_price"] = 67

    captaincy = copy.deepcopy(base)
    by_element = {pick["element"]: pick for pick in captaincy["picks"]}
    by_element[90040].update(is_captain=False, is_vice_captain=True)
    by_element[90401].update(is_captain=True, is_vice_captain=False)

    transfer = copy.deepcopy(base)
    sold = next(pick for pick in transfer["picks"] if pick["element"] == 90043)
    sold.update(element=90131, purchase_price=48, selling_price=48)

    # FPL leaves the limit empty. A chip of a new kind and one without a name are
    # pending, one chip of each half lacks an end of its window, and the chips come
    # in another order.
    unlimited = copy.deepcopy(base)
    unlimited["transfers"].update(limit=None, made=2)
    chips = unlimited["chips"]
    for chip in chips:
        chip["is_pending"] = False
    pending = dict(chips[2], is_pending=True)
    del chips[1]["stop_event"]  # The first free hit.
    del chips[4]["start_event"]  # The second wildcard.
    nameless = dict(pending)
    del nameless["name"]
    chips += [dict(pending, name="made-up-chip", chip_type="made-up"), nameless]
    chips.reverse()

    # No chip says whether it is pending, and one has no status either.
    all_made = copy.deepcopy(base)
    all_made["transfers"].update(limit=1, made=1)
    for chip in all_made["chips"]:
        del chip["is_pending"]
    del all_made["chips"][2]["status_for_entry"]

    # The free hit is active by its status alone.
    one_hit = copy.deepcopy(base)
    one_hit["transfers"].update(limit=1, made=2)
    one_hit["chips"][2]["is_pending"] = False
    one_hit["chips"][1]["status_for_entry"] = "active"
    del one_hit["chips"][1]["is_pending"]

    offline_fpl.answer(
        MY_TEAM_URL,
        *(
            httpx2.Response(200, json=data)
            for data in (
                base,
                same,
                repriced,
                captaincy,
                transfer,
                unlimited,
                all_made,
                one_hit,
            )
        ),
        httpx2.Response(
            403, json={"detail": "Authentication credentials were not provided."}
        ),
        httpx2.Response(401, json={"detail": "Invalid token."}),
        httpx2.Response(200, json=base),
    )
    # The squad that returns after that free hit is the one of gameweek 17.
    before_free_hit = fpl("entry-90000001-event-15-picks")
    before_free_hit["entry_history"]["event"] = 17
    offline_fpl.answer(
        "https://fantasy.premierleague.com/api/entry/90000001/event/17/picks/",
        httpx2.Response(200, json=before_free_hit),
    )
    offline_fpl.answer(
        f"{AUTHORITY}/token",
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
    # Gameweek 17's deadline is at 11:00. FPL's flags, as stored, call 17 next
    # throughout.
    first_time = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
    now = first_time
    app.dependency_overrides[current_time] = lambda: now
    app.include_router(router)
    # The token is due for a refresh at the first collection.
    connect(session_factory, first_time + timedelta(minutes=10))

    # A failure of the collector is to show as the answer's status.
    with TestClient(app, raise_server_exceptions=False) as client:
        # The squad refers to the gameweeks.
        client.post("/test/collect/bootstrap-static").raise_for_status()

        def collect_at(time: datetime) -> SquadSnapshot:
            nonlocal now
            now = time
            client.post("/test/collect/my-team").raise_for_status()
            squad = latest_squad(session_factory)
            assert squad is not None
            assert squad.fetched_at == time
            assert collected(session_factory, "my-team") == (time, CollectorStatus.OK)
            return squad

        first = collect_at(first_time)
        sent = [r for r in offline_fpl.requests if str(r.url) == MY_TEAM_URL]
        assert sent[-1].headers["X-Api-Authorization"] == (
            "Bearer made-up-next-access-token"
        )
        assert (first.source, first.entry_id, first.gameweek_id) == (
            SquadSource.MY_TEAM,
            90_000_001,
            17,
        )
        assert (first.bank, first.free_transfers) == (27, 2)
        assert first.active_chip == Chip.BENCH_BOOST
        assert sorted(first.picks, key=lambda pick: pick["slot"]) == in_picks(base)

        def chips_left(squad: SquadSnapshot) -> dict[str, list[str]]:
            assert squad.chips is not None
            return {half: sorted(names) for half, names in squad.chips.items()}

        second_half = ["3xc", "bboost", "freehit", "wildcard"]
        # Neither the played chips nor the active one.
        assert chips_left(first) == {"1": ["freehit"], "2": second_half}
        assert 0 < len(first.state_hash) <= 64

        again = collect_at(datetime(2026, 12, 26, 10, 30, tzinfo=UTC))
        assert again.state_hash == first.state_hash
        dearer = collect_at(datetime(2026, 12, 26, 10, 35, tzinfo=UTC))
        assert sorted(dearer.picks, key=lambda pick: pick["slot"]) == in_picks(repriced)
        assert dearer.state_hash == first.state_hash
        recaptained = collect_at(datetime(2026, 12, 26, 10, 40, tzinfo=UTC))
        assert recaptained.state_hash != first.state_hash
        traded = collect_at(datetime(2026, 12, 26, 10, 59, 59, tzinfo=UTC))
        assert traded.state_hash not in {first.state_hash, recaptained.state_hash}
        assert traded.gameweek_id == 17

        unknown = collect_at(datetime(2026, 12, 26, 11, 0, tzinfo=UTC))
        assert unknown.gameweek_id == 18
        assert unknown.free_transfers is None
        assert unknown.active_chip is None
        assert chips_left(unknown) == {
            "1": ["bboost"],
            "2": ["3xc", "bboost", "freehit"],
        }

        spent = collect_at(datetime(2026, 12, 26, 11, 5, tzinfo=UTC))
        assert spent.free_transfers == 0
        assert spent.active_chip is None
        # The chip without a status is not marked as played.
        assert chips_left(spent) == {"1": ["bboost", "freehit"], "2": second_half}

        hit = collect_at(datetime(2026, 12, 26, 11, 10, tzinfo=UTC))
        assert hit.free_transfers == 0
        assert hit.active_chip == Chip.FREE_HIT
        assert chips_left(hit) == {"1": ["bboost"], "2": second_half}
        assert hit.pre_fh_picks is not None
        assert [
            (p["element"], p["slot"], p["is_captain"], p["is_vice_captain"])
            for p in sorted(hit.pre_fh_picks, key=lambda pick: pick["slot"])
        ] == [
            (p["element"], p["position"], p["is_captain"], p["is_vice_captain"])
            for p in before_free_hit["picks"]
        ]

        def stored() -> tuple[Any, ...]:
            with session_factory() as session:
                squads = session.execute(
                    select(SquadSnapshot.__table__).order_by(SquadSnapshot.id)
                ).all()
                sign_in = session.execute(select(FplCredential.__table__)).all()
            return squads, sign_in, collected(session_factory, "my-team")

        before = stored()
        now = datetime(2026, 12, 26, 11, 15, tzinfo=UTC)
        for _ in (403, 401):
            assert client.post("/test/collect/my-team").status_code == 502
            assert stored() == before

        # While FPL answers, another entry is connected, or none. What the collector
        # then answers is left open.
        for connected in (90_000_002, None):
            hold = offline_fpl.hold(MY_TEAM_URL)
            with ThreadPoolExecutor() as threads:
                try:
                    collecting = threads.submit(client.post, "/test/collect/my-team")
                    assert hold.arrived.wait(5)
                    with session_factory.begin() as session:
                        credential = session.get_one(FplCredential, 1)
                        if connected is None:
                            session.delete(credential)
                        else:
                            credential.entry_id = connected
                    before = stored()
                finally:
                    hold.release()
                collecting.result()
            assert stored() == before
            if connected is not None:
                with session_factory.begin() as session:
                    session.get_one(FplCredential, 1).entry_id = 90_000_001


def test_my_team_is_not_read_without_a_next_gameweek(
    master_key, app, offline_fpl, fpl, session_factory
):
    offline_fpl.answer(MY_TEAM_URL, httpx2.Response(200, json=fpl("my-team-90000001")))
    last_deadline = fpl_time(fpl("bootstrap-static")["events"][-1]["deadline_time"])
    assert last_deadline is not None
    now = datetime(2026, 12, 26, 9, 0, tzinfo=UTC)
    app.dependency_overrides[current_time] = lambda: now
    app.include_router(router)
    connect(session_factory, last_deadline + timedelta(days=1))

    def stored() -> tuple[Any, ...]:
        with session_factory() as session:
            squads = session.execute(
                select(SquadSnapshot.__table__).order_by(SquadSnapshot.id)
            ).all()
            snapshot = session.execute(
                select(CollectorSnapshot.__table__).where(
                    CollectorSnapshot.name == "my-team"
                )
            ).all()
        return squads, snapshot

    def requested() -> int:
        return sum(str(r.url) == MY_TEAM_URL for r in offline_fpl.requests)

    # A failure of the collector is to show as the answer's status.
    with TestClient(app, raise_server_exceptions=False) as client:
        # No gameweek is stored yet.
        assert client.post("/test/collect/my-team").status_code == 200
        assert requested() == 0
        assert stored() == ([], [])

        client.post("/test/collect/bootstrap-static").raise_for_status()
        now = last_deadline - timedelta(seconds=1)
        client.post("/test/collect/my-team").raise_for_status()
        squad = latest_squad(session_factory)
        assert squad is not None
        assert squad.gameweek_id == 38
        before = stored()
        sent = requested()

        now = last_deadline
        assert client.post("/test/collect/my-team").status_code == 200
        assert requested() == sent
        assert stored() == before


@pytest.mark.parametrize(
    "sign_in", ["public-entry", "lapsed", "lapse-found", "no-key", "wrong-key"]
)
def test_my_team_without_a_working_sign_in_is_the_public_picks(
    request, monkeypatch, offline_fpl, fpl, sign_in
):
    # Before `app`, whose settings are read once.
    if sign_in != "no-key":
        key = "m" * 32 if sign_in == "wrong-key" else MASTER_KEY
        monkeypatch.setenv("PREMONITION_MASTER_KEY", key)
    app = request.getfixturevalue("app")
    session_factory = request.getfixturevalue("session_factory")

    base = fpl("entry-90000001-event-16-picks")

    def answer_of(gameweek: int, **changes: Any) -> Any:
        data = copy.deepcopy(base) | changes
        data["entry_history"]["event"] = gameweek
        return data

    # The same squad, listed in another order, with a field more and one less.
    same = answer_of(16, made_up_field={})
    same["picks"].reverse()
    for pick in same["picks"]:
        del pick["multiplier"]
        pick["made_up_field"] = 1

    captaincy = answer_of(16)
    by_element = {pick["element"]: pick for pick in captaincy["picks"]}
    by_element[90040].update(is_captain=False, is_vice_captain=True)
    by_element[90401].update(is_captain=True, is_vice_captain=False)

    def picks_url(gameweek: int) -> str:
        return (
            "https://fantasy.premierleague.com/api/"
            f"entry/90000001/event/{gameweek}/picks/"
        )

    for gameweek, answers in {
        1: [answer_of(1, active_chip=None)],
        16: [base, same, captaincy, base],
        17: [
            answer_of(17, active_chip=None),
            answer_of(17, active_chip="made-up-chip"),
        ],
        38: [answer_of(38, active_chip=None)],
    }.items():
        offline_fpl.answer(
            picks_url(gameweek),
            *(httpx2.Response(200, json=data) for data in answers),
        )
    # Only a lapse that is yet to be found sends a refresh: it fails twice for other
    # reasons first.
    if sign_in == "lapse-found":
        offline_fpl.answer(
            f"{AUTHORITY}/token",
            httpx2.ConnectError("refused"),
            httpx2.Response(503),
            httpx2.Response(400, json={"error": "invalid_grant"}),
            method="POST",
        )

    events = fpl("bootstrap-static")["events"]
    first_deadline = fpl_time(events[0]["deadline_time"])
    last_deadline = fpl_time(events[-1]["deadline_time"])
    assert first_deadline is not None
    assert last_deadline is not None
    # Gameweek 17's deadline is at 11:00. FPL's flags, as stored, still call 16
    # current after it.
    first_time = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
    now = first_time
    app.dependency_overrides[current_time] = lambda: now
    app.include_router(router)

    if sign_in == "public-entry":
        with session_factory.begin() as session:
            session.add(FplCredential(id=1, entry_id=90_000_001, updated_at=now))
    else:
        expires_at = {
            "lapsed": first_time,
            "lapse-found": first_time,
            # A token still good, and one due for a refresh.
            "no-key": datetime(2028, 1, 1, tzinfo=UTC),
            "wrong-key": datetime(2026, 1, 1, tzinfo=UTC),
        }[sign_in]
        connect(session_factory, expires_at)
    with session_factory.begin() as session:
        if sign_in == "lapsed":
            session.get_one(FplCredential, 1).lapsed_at = first_time - timedelta(1)
        if sign_in == "wrong-key":
            # The key the stored tokens are encrypted under.
            session.add(
                VaultKey(
                    id=1,
                    key_fingerprint=key_fingerprint(MASTER_KEY),
                    created_at=datetime(2026, 8, 1, tzinfo=UTC),
                )
            )

    def requested() -> list[str]:
        return [
            str(r.url)
            for r in offline_fpl.requests
            if "/picks/" in str(r.url) or "/my-team/" in str(r.url)
        ]

    def stored() -> tuple[Any, ...]:
        with session_factory() as session:
            squads = session.execute(
                select(SquadSnapshot.__table__).order_by(SquadSnapshot.id)
            ).all()
            snapshot = session.execute(
                select(CollectorSnapshot.__table__).where(
                    CollectorSnapshot.name == "my-team"
                )
            ).all()
        return squads, snapshot

    # A failure of the collector is to show as the answer's status.
    with TestClient(app, raise_server_exceptions=False) as client:
        # The squad refers to the gameweeks.
        client.post("/test/collect/bootstrap-static").raise_for_status()

        if sign_in == "lapse-found":
            for _ in ("network failure", "game updating"):
                assert client.post("/test/collect/my-team").status_code != 200
                assert requested() == []
                assert stored() == ([], [])

        def collect_at(time: datetime, gameweek: int) -> SquadSnapshot:
            nonlocal now
            now = time
            assert client.post("/test/collect/my-team").status_code == 200
            assert requested()[-1] == picks_url(gameweek)
            with session_factory() as session:
                squad = session.scalars(
                    select(SquadSnapshot).where(SquadSnapshot.fetched_at == time)
                ).one()
            assert squad.gameweek_id == gameweek
            assert collected(session_factory, "my-team") == (time, CollectorStatus.OK)
            return squad

        first = collect_at(first_time, 16)
        assert (first.source, first.entry_id) == (SquadSource.PUBLIC, 90_000_001)
        assert (first.bank, first.free_transfers, first.chips) == (None, None, None)
        assert first.active_chip == Chip.TRIPLE_CAPTAIN
        assert [
            (p["element"], p["slot"], p["is_captain"], p["is_vice_captain"])
            for p in sorted(first.picks, key=lambda pick: pick["slot"])
        ] == [
            (p["element"], p["position"], p["is_captain"], p["is_vice_captain"])
            for p in base["picks"]
        ]
        assert all(
            p.get("purchase_price") is None and p.get("selling_price") is None
            for p in first.picks
        )
        assert 0 < len(first.state_hash) <= 64

        again = collect_at(datetime(2026, 12, 26, 10, 30, tzinfo=UTC), 16)
        assert again.state_hash == first.state_hash
        recaptained = collect_at(datetime(2026, 12, 26, 10, 40, tzinfo=UTC), 16)
        assert recaptained.state_hash != first.state_hash
        collect_at(datetime(2026, 12, 26, 10, 59, 59, tzinfo=UTC), 16)
        no_chip = collect_at(datetime(2026, 12, 26, 11, 0, tzinfo=UTC), 17)
        assert no_chip.active_chip is None
        unknown = collect_at(datetime(2026, 12, 26, 11, 5, tzinfo=UTC), 17)
        assert unknown.active_chip is None

        before, sent = stored(), requested()
        now = first_deadline - timedelta(seconds=1)
        assert client.post("/test/collect/my-team").status_code == 200
        assert (stored(), requested()) == (before, sent)
        collect_at(first_deadline, 1)
        collect_at(last_deadline, 38)

        # While FPL answers, another entry is connected, or none. What the collector
        # then answers is left open.
        now = last_deadline + timedelta(hours=1)
        for connected in (90_000_002, None):
            hold = offline_fpl.hold(picks_url(38))
            with ThreadPoolExecutor() as threads:
                try:
                    collecting = threads.submit(client.post, "/test/collect/my-team")
                    assert hold.arrived.wait(5)
                    with session_factory.begin() as session:
                        credential = session.get_one(FplCredential, 1)
                        if connected is None:
                            session.delete(credential)
                        else:
                            credential.entry_id = connected
                    before = stored()
                finally:
                    hold.release()
                collecting.result()
            assert stored() == before
            if connected is not None:
                with session_factory.begin() as session:
                    session.get_one(FplCredential, 1).entry_id = 90_000_001

        # No entry is stored: first no sign-in row at all, then one without an entry.
        sent = requested()
        assert client.post("/test/collect/my-team").status_code == 200
        with session_factory.begin() as session:
            session.add(FplCredential(id=1, updated_at=now))
        assert client.post("/test/collect/my-team").status_code == 200
        assert (stored(), requested()) == (before, sent)

    assert not [url for url in requested() if "/my-team/" in url]


def test_an_entry_without_public_picks_yet_is_collected_and_keeps_its_last_squad(
    master_key, app, offline_fpl, fpl, session_factory
):
    not_found = httpx2.Response(404, json={"detail": "Not found."})
    offline_fpl.answer(
        MY_TEAM_URL, httpx2.Response(200, json=fpl("my-team-90000001")), not_found
    )
    # The entry joined after the deadline of gameweek 16, the current one.
    offline_fpl.answer(
        "https://fantasy.premierleague.com/api/entry/90000001/event/16/picks/",
        not_found,
    )
    signed_in_at = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
    now = signed_in_at
    app.dependency_overrides[current_time] = lambda: now
    app.include_router(router)
    connect(session_factory, datetime(2028, 1, 1, tzinfo=UTC))

    # A failure of the collector is to show as the answer's status.
    with TestClient(app, raise_server_exceptions=False) as client:
        client.post("/test/collect/bootstrap-static").raise_for_status()
        client.post("/test/collect/my-team").raise_for_status()

        # Every signed-in entry has a team: that FPL has none is a failure.
        now = datetime(2026, 12, 23, 10, 0, tzinfo=UTC)
        assert client.post("/test/collect/my-team").status_code == 502
        assert collected(session_factory, "my-team") == (
            signed_in_at,
            CollectorStatus.OK,
        )

        with session_factory.begin() as session:
            session.get_one(FplCredential, 1).lapsed_at = now
        now = datetime(2026, 12, 23, 11, 0, tzinfo=UTC)
        assert client.post("/test/collect/my-team").status_code == 200

    assert collected(session_factory, "my-team") == (now, CollectorStatus.OK)
    squad = latest_squad(session_factory)
    assert squad is not None
    assert (squad.source, squad.fetched_at) == (SquadSource.MY_TEAM, signed_in_at)


def test_a_squad_with_a_free_hit_also_holds_the_squad_that_returns(
    master_key, app, offline_fpl, fpl, session_factory
):
    def picks_url(gameweek: int) -> str:
        return (
            "https://fantasy.premierleague.com/api/"
            f"entry/90000001/event/{gameweek}/picks/"
        )

    def answer(url: str, *answers: Any) -> None:
        offline_fpl.answer(
            url,
            *(
                httpx2.Response(403, json={"detail": "Forbidden."})
                if data is None
                else httpx2.Response(200, json=data)
                for data in answers
            ),
        )

    # The players a Free Hit brings in, by those they replace.
    temporary = {90043: 90131, 90040: 90162, 90084: 90147}

    def brought_in(data: Any) -> Any:
        data = copy.deepcopy(data)
        for pick in data["picks"]:
            if pick["element"] in temporary:
                pick["element"] = temporary[pick["element"]]
                if "purchase_price" in pick:
                    pick.update(purchase_price=44, selling_price=44)
        return data

    base = fpl("my-team-90000001")
    # No chip is active.
    base["chips"][2]["is_pending"] = False
    # A player is sold and bought again at another price, with a Bench Boost.
    rebought = copy.deepcopy(base)
    by_element = {pick["element"]: pick for pick in rebought["picks"]}
    by_element[90084].update(purchase_price=53, selling_price=53)
    rebought["chips"][2]["is_pending"] = True
    # A Free Hit, recognised by either sign of an active chip.
    pending = brought_in(rebought)
    pending["chips"][2]["is_pending"] = False
    by_status = copy.deepcopy(pending)
    pending["chips"][1]["is_pending"] = True
    by_status["chips"][1]["status_for_entry"] = "active"

    public = fpl("entry-90000001-event-16-picks")
    public_free_hit = brought_in(public) | {"active_chip": "freehit"}
    before_gameweek_5 = fpl("entry-90000001-event-4-picks")
    before_gameweek_16 = fpl("entry-90000001-event-15-picks")

    def returning(picks: Any, bought: Any) -> list[tuple[Any, ...]]:
        """The picks of `picks`, with what the squad `bought` says was paid."""
        prices = {p["element"]: p["purchase_price"] for p in bought["picks"]}
        return [
            (
                p["element"],
                p["position"],
                p["is_captain"],
                p["is_vice_captain"],
                prices.get(p["element"]),
                None,
            )
            for p in picks["picks"]
        ]

    def held(squad: SquadSnapshot) -> list[tuple[Any, ...]]:
        assert squad.pre_fh_picks is not None
        return [
            (
                p["element"],
                p["slot"],
                p["is_captain"],
                p["is_vice_captain"],
                p.get("purchase_price"),
                p.get("selling_price"),
            )
            for p in sorted(squad.pre_fh_picks, key=lambda pick: pick["slot"])
        ]

    def stored() -> tuple[Any, ...]:
        with session_factory() as session:
            squads = session.execute(
                select(SquadSnapshot.__table__).order_by(SquadSnapshot.id)
            ).all()
            snapshot = session.execute(
                select(CollectorSnapshot.__table__).where(
                    CollectorSnapshot.name == "my-team"
                )
            ).all()
        return squads, snapshot

    def lapsed(at: datetime | None) -> None:
        with session_factory.begin() as session:
            session.get_one(FplCredential, 1).lapsed_at = at

    def store_another_entrys_squad(gameweek: int, at: datetime, data: Any) -> None:
        """Store the signed-in squad of `data` as another's, who paid more."""
        picks = in_picks(data)
        for pick in picks:
            pick["purchase_price"] += 3
            pick["selling_price"] += 3
        with session_factory.begin() as session:
            session.add(
                SquadSnapshot(
                    entry_id=90_000_002,
                    gameweek_id=gameweek,
                    fetched_at=at,
                    bank=5,
                    free_transfers=1,
                    picks=picks,
                    chips={"1": ["freehit", "wildcard"], "2": []},
                    state_hash="made-up",
                    source=SquadSource.MY_TEAM,
                )
            )

    now = datetime(2026, 9, 11, 9, 0, tzinfo=UTC)
    app.dependency_overrides[current_time] = lambda: now
    app.include_router(router)
    connect(session_factory, datetime(2028, 1, 1, tzinfo=UTC))

    # A failure of the collector is to show as the answer's status.
    with TestClient(app, raise_server_exceptions=False) as client:
        client.post("/test/collect/bootstrap-static").raise_for_status()

        def collect_at(time: datetime, *urls: str) -> SquadSnapshot:
            nonlocal now
            now = time
            sent = len(offline_fpl.requests)
            assert client.post("/test/collect/my-team").status_code == 200
            assert sorted(str(r.url) for r in offline_fpl.requests[sent:]) == sorted(
                urls
            )
            with session_factory() as session:
                return session.scalars(
                    select(SquadSnapshot).where(SquadSnapshot.fetched_at == time)
                ).one()

        def nothing_is_stored_without_the_second_answer(url: str, data: Any) -> None:
            before = stored()
            answer(url, None, data)
            assert client.post("/test/collect/my-team").status_code == 502
            assert stored() == before

            # Another entry is connected while FPL answers.
            hold = offline_fpl.hold(url)
            with ThreadPoolExecutor() as threads:
                try:
                    collecting = threads.submit(client.post, "/test/collect/my-team")
                    assert hold.arrived.wait(5)
                    # No transaction is held meanwhile: this one can write.
                    with session_factory.begin() as session:
                        session.get_one(FplCredential, 1).entry_id = 90_000_002
                finally:
                    hold.release()
                collecting.result()
            assert stored() == before
            with session_factory.begin() as session:
                session.get_one(FplCredential, 1).entry_id = 90_000_001

        # Gameweek 4 is next: no Free Hit.
        answer(MY_TEAM_URL, base)
        squad = collect_at(now, MY_TEAM_URL)
        assert squad.pre_fh_picks is None

        # The sign-in lapses. The public squad of gameweek 4, which has no prices, is
        # stored, and gameweek 5 is played with a Free Hit.
        lapsed(now)
        answer(picks_url(4), before_gameweek_5)
        squad = collect_at(datetime(2026, 9, 12, 13, 0, tzinfo=UTC), picks_url(4))
        assert squad.pre_fh_picks is None
        # Stored later than this entry's last signed-in squad.
        store_another_entrys_squad(4, datetime(2026, 9, 12, 10, 0, tzinfo=UTC), base)
        now = datetime(2026, 9, 19, 9, 0, tzinfo=UTC)
        answer(picks_url(5), public_free_hit)
        nothing_is_stored_without_the_second_answer(picks_url(4), before_gameweek_5)
        # A second collection still finds the prices of the last sign-in.
        for hour in (10, 11):
            squad = collect_at(
                datetime(2026, 9, 19, hour, 0, tzinfo=UTC), picks_url(5), picks_url(4)
            )
            assert {p["element"] for p in squad.picks} >= set(temporary.values())
            assert held(squad) == returning(before_gameweek_5, base)

        answer(picks_url(6), public | {"active_chip": None})
        squad = collect_at(datetime(2026, 10, 11, 9, 0, tzinfo=UTC), picks_url(6))
        assert squad.pre_fh_picks is None

        # Signed in again. Gameweek 15 is next, then 16 with a Free Hit.
        lapsed(None)
        answer(MY_TEAM_URL, rebought)
        squad = collect_at(datetime(2026, 12, 12, 9, 0, tzinfo=UTC), MY_TEAM_URL)
        assert squad.pre_fh_picks is None
        store_another_entrys_squad(
            15, datetime(2026, 12, 12, 10, 0, tzinfo=UTC), rebought
        )

        now = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
        answer(MY_TEAM_URL, pending)
        nothing_is_stored_without_the_second_answer(picks_url(15), before_gameweek_16)
        # The squad stored during the Free Hit no longer has the replaced players.
        for hour, data in ((10, pending), (11, by_status)):
            answer(MY_TEAM_URL, data)
            squad = collect_at(
                datetime(2026, 12, 18, hour, 0, tzinfo=UTC),
                MY_TEAM_URL,
                picks_url(15),
            )
            assert {p["element"] for p in squad.picks} >= set(temporary.values())
            assert held(squad) == returning(before_gameweek_16, rebought)


def test_a_free_hit_of_an_entry_without_a_squad_before_it_returns_no_squad(
    master_key, app, offline_fpl, fpl, session_factory
):
    team = fpl("my-team-90000001")
    team["chips"][2]["is_pending"] = False
    team["chips"][1]["is_pending"] = True  # The Free Hit of the first half.
    offline_fpl.answer(MY_TEAM_URL, httpx2.Response(200, json=team))
    # Gameweek 17 is the first one that the entry plays.
    offline_fpl.answer(
        "https://fantasy.premierleague.com/api/entry/90000001/event/16/picks/",
        httpx2.Response(404, json={"detail": "Not found."}),
    )
    now = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
    app.dependency_overrides[current_time] = lambda: now
    app.include_router(router)
    connect(session_factory, datetime(2028, 1, 1, tzinfo=UTC))

    # A failure of the collector is to show as the answer's status.
    with TestClient(app, raise_server_exceptions=False) as client:
        client.post("/test/collect/bootstrap-static").raise_for_status()
        assert client.post("/test/collect/my-team").status_code == 200

    assert collected(session_factory, "my-team") == (now, CollectorStatus.OK)
    squad = latest_squad(session_factory)
    assert squad is not None
    assert (squad.gameweek_id, squad.active_chip) == (17, Chip.FREE_HIT)
    assert squad.pre_fh_picks is None


@router.post("/test/collect/set-piece-notes")
async def collect_set_piece_notes(
    fpl: FplClientDep,
    session_factory: SessionFactoryDep,
    now: Annotated[datetime, Depends(current_time)],
) -> None:
    collector: SignalCollector = SetPieceNotesCollector(fpl, session_factory)
    await collector.collect(now)


def in_notes(data: Any) -> list[tuple[int, str, str, bool]]:
    """What `data`, an answer of `team/set-piece-notes/`, says of what is stored."""
    return sorted(
        (
            team["id"],
            note["info_message"],
            note["source_link"],
            note["external_link"],
        )
        for team in data["teams"]
        for note in team["notes"]
    )


def notes_in_database(session_factory) -> list[tuple[int, str, str, bool]]:
    query = select(
        SetPieceNote.team_id,
        SetPieceNote.info_message,
        SetPieceNote.source_link,
        SetPieceNote.external_link,
    )
    with session_factory() as session:
        return sorted(tuple(row) for row in session.execute(query))


def note(info_message: str, source_link: str = "", external_link: bool = True) -> Any:
    return {
        "external_link": external_link,
        "info_message": info_message,
        "source_link": source_link,
    }


def test_set_piece_notes_are_stored_and_replace_the_earlier_collection(
    app, offline_fpl, fpl, session_factory
):
    first = fpl("set-piece-notes")
    # The recording has one note a club. FPL also sends several, or none.
    first["teams"][0]["notes"] += [
        note(
            "Player90001 took the last penalty.",
            "https://example.test/news/penalties",
        ),
        note(
            "Player90002 takes corners from both sides.",
            "https://www.premierleague.com/news/made-up",
            external_link=False,
        ),
    ]
    first["teams"][1]["notes"] = []
    second = copy.deepcopy(first)
    second["last_updated"] = "2026-12-21T10:00:00Z"
    # A note goes and another is rewritten; one club loses its last note and another
    # gets its first.
    del second["teams"][0]["notes"][1]
    second["teams"][0]["notes"][1]["info_message"] = "Player90003 now takes corners."
    second["teams"][1]["notes"] = [note("Player90004 is first on free-kicks.")]
    second["teams"][2]["notes"] = []

    offline_fpl.answer(
        "https://fantasy.premierleague.com/api/team/set-piece-notes/",
        httpx2.Response(200, json=first),
        httpx2.Response(200, json=second),
        httpx2.Response(404, json={"detail": "Not found."}),
    )
    first_time = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
    second_time = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)
    now = first_time
    app.dependency_overrides[current_time] = lambda: now
    app.include_router(router)

    with TestClient(app) as client:
        # Notes refer to the clubs.
        client.post("/test/collect/bootstrap-static").raise_for_status()
        client.post("/test/collect/set-piece-notes").raise_for_status()
        assert notes_in_database(session_factory) == in_notes(first)
        assert collected(session_factory, "set-piece-notes") == (
            first_time,
            CollectorStatus.OK,
        )

        now = second_time
        client.post("/test/collect/set-piece-notes").raise_for_status()
        assert notes_in_database(session_factory) == in_notes(second)
        assert collected(session_factory, "set-piece-notes") == (
            second_time,
            CollectorStatus.OK,
        )

        now = datetime(2026, 12, 22, 10, 0, tzinfo=UTC)
        assert client.post("/test/collect/set-piece-notes").status_code == 502

    assert notes_in_database(session_factory) == in_notes(second)
    assert collected(session_factory, "set-piece-notes") == (
        second_time,
        CollectorStatus.OK,
    )


@router.post("/test/collect/league-standings")
async def collect_league_standings(
    fpl: FplClientDep,
    session_factory: SessionFactoryDep,
    now: Annotated[datetime, Depends(current_time)],
) -> None:
    collector: SignalCollector = LeagueStandingsCollector(fpl, session_factory)
    await collector.collect(now)


def standings_url(league: int) -> str:
    return f"https://fantasy.premierleague.com/api/leagues-classic/{league}/standings/"


def in_standings(
    results: list[dict[str, Any]], time: datetime
) -> dict[tuple[int, int], tuple[Any, ...]]:
    """What `results`, collected for league 80000001 at `time`, says of its rivals."""
    return {
        (80_000_001, result["entry"]): (
            result["player_name"],
            result["entry_name"],
            result["rank"],
            result["total"],
            result["event_total"],
            False,
            [],
            time,
        )
        for result in results
    }


def rivals_in_database(session_factory) -> dict[tuple[int, int], tuple[Any, ...]]:
    query = select(
        Rival.league_id,
        Rival.entry_id,
        Rival.player_name,
        Rival.entry_name,
        Rival.rank,
        Rival.total,
        Rival.event_total,
        Rival.pinned,
        Rival.chips_used,
        Rival.fetched_at,
    )
    with session_factory() as session:
        return {
            (row[0], row[1]): tuple(row[2:]) for row in session.execute(query).all()
        }


def stored_rival(league: int, entry: int, **values: Any) -> Rival:
    return Rival(
        league_id=league,
        entry_id=entry,
        player_name="Former Manager",
        entry_name="Former Team",
        rank=30,
        total=900,
        event_total=40,
        fetched_at=datetime(2026, 12, 14, 9, 0, tzinfo=UTC),
        **{"pinned": False, "chips_used": []} | values,
    )


def test_the_top_50_of_the_selected_league_are_stored_as_rivals(
    app, offline_fpl, fpl, session_factory
):
    second = fpl("leagues-classic-80000001-standings")
    recorded = second["standings"]["results"]
    # The recording is cut to 10 entries. FPL sends 50 a page: here one more than
    # that, to show the cap.
    first = copy.deepcopy(second)
    first["standings"]["results"] += [
        recorded[-1]
        | {
            "entry": 91_000_000 + rank,
            "entry_name": f"Made-up Team {rank}",
            "player_name": f"Made-up Manager {rank}",
            "rank": rank,
            "rank_sort": rank,
            "total": 1119 - rank,
        }
        for rank in range(11, 52)
    ]
    top_50 = copy.deepcopy(first["standings"]["results"][:50])

    # A week on: the leader has left the top 50, the others have moved, and FPL
    # sends a field more.
    staying = recorded[1:]
    for place, result in enumerate(staying, start=1):
        result.update(
            rank=place,
            rank_sort=place,
            total=result["total"] + 60,
            event_total=60,
            entry_name=f"{result['entry_name']} Again",
            player_name=f"{result['player_name']} Again",
            made_up_field=1,
        )
    second["standings"]["results"] = staying
    second["made_up_field"] = {}

    offline_fpl.answer(
        standings_url(80_000_001),
        httpx2.Response(200, json=first),
        httpx2.Response(200, json=second),
        httpx2.Response(403, json={"detail": "Forbidden."}),
        httpx2.Response(503),
        httpx2.Response(200, json=first),
    )
    offline_fpl.answer(standings_url(80_000_002), httpx2.Response(200, json=first))
    first_time = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
    second_time = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)
    now = first_time
    app.dependency_overrides[current_time] = lambda: now
    app.include_router(router)

    # Stored already: a pinned rival who is still listed, two who are not, and two of
    # another league, one of them listed in this one too.
    known = top_50[1]["entry"]
    chips = [{"name": "wildcard", "event": 3}]
    with session_factory.begin() as session:
        session.add_all(
            League(
                id=league,
                name=f"Made-up League {league}",
                league_type=LeagueType.CLASSIC,
                selected=False,
            )
            for league in (80_000_001, 80_000_002)
        )
        session.add_all(
            [
                stored_rival(80_000_001, known, pinned=True, chips_used=chips),
                stored_rival(80_000_001, 90_000_998),
                stored_rival(80_000_001, 90_000_999, pinned=True),
                stored_rival(80_000_002, known),
                stored_rival(80_000_002, 90_000_997, pinned=True, chips_used=chips),
            ]
        )
    before_any = rivals_in_database(session_factory)
    other = {key: rival for key, rival in before_any.items() if key[0] == 80_000_002}

    def stored() -> tuple[Any, ...]:
        with session_factory() as session:
            snapshot = session.execute(
                select(CollectorSnapshot.__table__).where(
                    CollectorSnapshot.name == "league-standings"
                )
            ).all()
        return rivals_in_database(session_factory), snapshot

    def expected(
        results: list[dict[str, Any]], time: datetime
    ) -> dict[tuple[int, int], tuple[Any, ...]]:
        rivals = in_standings(results, time)
        kept = rivals[80_000_001, known]
        rivals[80_000_001, known] = (*kept[:5], True, chips, time)
        return rivals | other

    # A failure of the collector is to show as the answer's status.
    with TestClient(app, raise_server_exceptions=False) as client:
        # No league is selected.
        assert client.post("/test/collect/league-standings").status_code == 200
        assert offline_fpl.requests == []
        assert stored() == (before_any, [])

        with session_factory.begin() as session:
            assert choose_league(session, 80_000_001)
        assert client.post("/test/collect/league-standings").status_code == 200
        assert rivals_in_database(session_factory) == expected(top_50, first_time)
        assert collected(session_factory, "league-standings") == (
            first_time,
            CollectorStatus.OK,
        )

        # The one who was pinned and had played a chip is now the leader.
        now = second_time
        assert client.post("/test/collect/league-standings").status_code == 200
        assert rivals_in_database(session_factory) == expected(staying, second_time)
        assert collected(session_factory, "league-standings") == (
            second_time,
            CollectorStatus.OK,
        )

        before = stored()
        now = datetime(2026, 12, 22, 10, 0, tzinfo=UTC)
        assert client.post("/test/collect/league-standings").status_code == 502
        assert stored() == before
        assert client.post("/test/collect/league-standings").status_code != 200
        assert stored() == before

        # While FPL answers, another league is selected, or none is any more. What
        # the collector then answers is left open.
        for league in (80_000_001, 80_000_002):
            hold = offline_fpl.hold(standings_url(league))
            with ThreadPoolExecutor() as threads:
                try:
                    collecting = threads.submit(
                        client.post, "/test/collect/league-standings"
                    )
                    assert hold.arrived.wait(5)
                    with session_factory.begin() as session:
                        if league == 80_000_001:
                            assert choose_league(session, 80_000_002)
                        else:
                            session.execute(update(League).values(selected=False))
                    before = stored()
                finally:
                    hold.release()
                collecting.result()
            assert stored() == before


def test_a_selected_league_that_fpl_no_longer_has_is_collected_without_rivals(
    app, offline_fpl, fpl, session_factory
):
    # Its administrator has deleted it, so the entry's leagues do not list it either.
    offline_fpl.answer(
        standings_url(80_000_099), httpx2.Response(404, json={"detail": "Not found."})
    )
    now = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)
    app.dependency_overrides[current_time] = lambda: now
    app.include_router(router)
    with session_factory.begin() as session:
        session.add(FplCredential(id=1, entry_id=90_000_001, updated_at=now))
        session.add(
            League(
                id=80_000_099,
                name="Made-up Deleted League",
                league_type=LeagueType.CLASSIC,
                selected=True,
            )
        )
        session.add(stored_rival(80_000_099, 90_000_002))

    # A failure of the collector is to show as the answer's status.
    with TestClient(app, raise_server_exceptions=False) as client:
        assert client.post("/test/collect/league-standings").status_code == 200

    assert rivals_in_database(session_factory) == {}
    assert collected(session_factory, "league-standings") == (now, CollectorStatus.OK)


def test_the_users_own_entry_is_stored_among_the_rivals_also_outside_the_top_50(
    app, offline_fpl, fpl, session_factory
):
    def entry_url(entry: int) -> str:
        return f"https://fantasy.premierleague.com/api/entry/{entry}/"

    def answer(url: str, data: Any) -> None:
        offline_fpl.answer(url, httpx2.Response(200, json=data))

    # The league started in gameweek 6, so its totals are not the overall ones.
    standings = fpl("leagues-classic-80000001-standings")
    standings["league"]["start_event"] = 6
    recorded = standings["standings"]["results"]
    for result in recorded:
        result["total"] -= 335
    # The recording is cut to 10 entries: a full page of 50.
    recorded += [
        recorded[-1]
        | {
            "entry": 91_000_000 + rank,
            "entry_name": f"Made-up Team {rank}",
            "player_name": f"Made-up Manager {rank}",
            "rank": rank,
            "rank_sort": rank,
            "total": 784 - rank,
        }
        for rank in range(11, 51)
    ]
    top_50 = copy.deepcopy(recorded)

    own = fpl("entry-90000001")
    # The selected league is neither the first FPL lists nor the first private one.
    own["leagues"]["classic"].reverse()

    def of_league(entry: Any) -> Any:
        """What `entry`, an answer of `entry/{id}/`, says of league 80000001."""
        [league] = [
            league
            for league in entry["leagues"]["classic"]
            if league["id"] == 80_000_001
        ]
        return league

    def overall(entry: Any) -> Any:
        """Of those of the league's `active_phases`, the one of the whole season."""
        [phase] = [p for p in of_league(entry)["active_phases"] if p["phase"] == 1]
        return phase

    of_league(own)["start_event"] = 6
    overall(own)["total"] = 653
    # December, with its own total, is listed before the whole season.
    of_league(own)["active_phases"].sort(key=lambda phase: phase["phase"] != 6)

    # Another entry of the same manager, without a rank in the league yet.
    other = copy.deepcopy(own) | {"id": 90_000_002, "name": "Made-up Second Team"}
    of_league(other).update(entry_rank=None, entry_last_rank=None)
    unlisted = copy.deepcopy(other)
    unlisted["leagues"]["classic"].remove(of_league(unlisted))

    def with_own_at(place: int) -> Any:
        """The standings with the own entry in `place`, after those above it."""
        data = copy.deepcopy(standings)
        results = data["standings"]["results"]
        for result in results[place - 1 :]:
            result.update(rank=result["rank"] + 1, rank_sort=result["rank_sort"] + 1)
        results.insert(
            place - 1,
            results[-1]
            | {
                "entry": 90_000_001,
                "entry_name": "Test Team 1",
                "player_name": "Manager1 Test1",
                "rank": place,
                "rank_sort": place,
                "event_total": 110,
                "total": 785 - place,
            },
        )
        return data

    def own_row(
        time: datetime,
        rank: int = 732,
        total: int = 653,
        event_total: int = 110,
        pinned: bool = False,
        chips: list[dict[str, Any]] | None = None,
    ) -> dict[tuple[int, int], tuple[Any, ...]]:
        return {
            (80_000_001, 90_000_001): (
                "Manager1 Test1",
                "Test Team 1",
                rank,
                total,
                event_total,
                pinned,
                chips or [],
                time,
            )
        }

    now = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
    app.dependency_overrides[current_time] = lambda: now
    app.include_router(router)
    with session_factory.begin() as session:
        session.add(FplCredential(id=1, entry_id=90_000_001, updated_at=now))
        session.add_all(
            League(
                id=league,
                name=f"Made-up League {league}",
                league_type=LeagueType.CLASSIC,
                selected=league == 80_000_001,
            )
            for league in (80_000_001, 80_000_002)
        )

    def stored() -> tuple[Any, ...]:
        with session_factory() as session:
            snapshot = session.execute(
                select(CollectorSnapshot.__table__).where(
                    CollectorSnapshot.name == "league-standings"
                )
            ).all()
        return rivals_in_database(session_factory), snapshot

    # A failure of the collector is to show as the answer's status.
    with TestClient(app, raise_server_exceptions=False) as client:

        def collect_at(time: datetime, *urls: str) -> dict[tuple[int, int], Any]:
            nonlocal now
            now = time
            sent = len(offline_fpl.requests)
            assert client.post("/test/collect/league-standings").status_code == 200
            if urls:
                requested = [str(r.url) for r in offline_fpl.requests[sent:]]
                assert sorted(requested) == sorted(urls)
            assert collected(session_factory, "league-standings") == (
                time,
                CollectorStatus.OK,
            )
            return rivals_in_database(session_factory)

        answer(standings_url(80_000_001), standings)
        answer(entry_url(90_000_001), own)
        time = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
        rivals = collect_at(time)
        assert rivals == in_standings(top_50, time) | own_row(time)

        # The user pins the entry, and its chips are collected. It has moved up.
        chips = [{"name": "wildcard", "event": 3}]
        with session_factory.begin() as session:
            session.execute(
                update(Rival)
                .where(Rival.entry_id == 90_000_001)
                .values(pinned=True, chips_used=chips)
            )
        of_league(own).update(entry_rank=731, entry_last_rank=732)
        answer(entry_url(90_000_001), own)
        time = datetime(2026, 12, 16, 9, 0, tzinfo=UTC)
        rivals = collect_at(time)
        assert rivals == in_standings(top_50, time) | own_row(
            time, rank=731, pinned=True, chips=chips
        )

        # FPL leaves the points empty.
        empty = copy.deepcopy(own) | {"summary_event_points": None}
        overall(empty)["total"] = None
        answer(entry_url(90_000_001), empty)
        time = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)
        rivals = collect_at(time)
        assert rivals == in_standings(top_50, time) | own_row(
            time, rank=731, total=0, event_total=0, pinned=True, chips=chips
        )

        # The entry is not answered.
        before = stored()
        now = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
        offline_fpl.answer(
            entry_url(90_000_001),
            httpx2.Response(404, json={"detail": "Not found."}),
            httpx2.Response(503),
        )
        assert client.post("/test/collect/league-standings").status_code == 502
        assert stored() == before
        assert client.post("/test/collect/league-standings").status_code != 200
        assert stored() == before

        # While FPL answers either request, another league is selected or another
        # entry connected. What the collector then answers is left open.
        answer(entry_url(90_000_001), own)
        answer(entry_url(90_000_002), other)
        for url, league, entry in (
            (entry_url(90_000_001), 80_000_002, 90_000_001),
            (entry_url(90_000_001), 80_000_001, 90_000_002),
            (standings_url(80_000_001), 80_000_001, 90_000_002),
        ):
            hold = offline_fpl.hold(url)
            with ThreadPoolExecutor() as threads:
                try:
                    collecting = threads.submit(
                        client.post, "/test/collect/league-standings"
                    )
                    assert hold.arrived.wait(5)
                    # No transaction is held meanwhile: this one can write.
                    with session_factory.begin() as session:
                        assert choose_league(session, league)
                        session.get_one(FplCredential, 1).entry_id = entry
                    before = stored()
                finally:
                    hold.release()
                collecting.result()
            assert stored() == before
            with session_factory.begin() as session:
                assert choose_league(session, 80_000_001)
                session.get_one(FplCredential, 1).entry_id = 90_000_001

        # The last place of the top 50.
        at_50 = with_own_at(50)
        answer(standings_url(80_000_001), at_50)
        time = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)
        rivals = collect_at(time, standings_url(80_000_001))
        listed = in_standings(at_50["standings"]["results"][:50], time)
        assert rivals == listed | own_row(
            time, rank=50, total=735, pinned=True, chips=chips
        )

        # One place below it.
        of_league(own).update(entry_rank=51, entry_last_rank=50)
        overall(own)["total"] = 734
        answer(entry_url(90_000_001), own)
        answer(standings_url(80_000_001), with_own_at(51))
        time = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
        rivals = collect_at(time, standings_url(80_000_001), entry_url(90_000_001))
        assert rivals == in_standings(top_50, time) | own_row(
            time, rank=51, total=734, pinned=True, chips=chips
        )

        # Another entry is connected, which FPL gives no rank in the league, and
        # then does not list the league for.
        with session_factory.begin() as session:
            session.get_one(FplCredential, 1).entry_id = 90_000_002
        answer(standings_url(80_000_001), standings)
        for day, data in ((21, other), (22, unlisted)):
            answer(entry_url(90_000_002), data)
            time = datetime(2026, 12, day, 9, 0, tzinfo=UTC)
            assert collect_at(time) == in_standings(top_50, time)


@router.post("/test/collect/rival-chips")
async def collect_rival_chips(
    fpl: FplClientDep,
    session_factory: SessionFactoryDep,
    now: Annotated[datetime, Depends(current_time)],
) -> None:
    collector: SignalCollector = RivalChipsCollector(fpl, session_factory)
    await collector.collect(now)


def history_url(entry: int) -> str:
    return f"https://fantasy.premierleague.com/api/entry/{entry}/history/"


def test_the_chips_played_by_the_rivals_of_the_selected_league_are_stored(
    app, offline_fpl, fpl, session_factory
):
    rivals = [90_000_001, 90_000_002, 90_000_003]
    # Stored before: nothing, a chip that FPL no longer reports, and another week.
    stored_before = [
        [],
        [{"name": "freehit", "event": 9}],
        [{"name": "wildcard", "event": 4}],
    ]
    recorded = [
        (chip["name"], chip["event"]) for chip in fpl("entry-90000001-history")["chips"]
    ]
    with session_factory.begin() as session:
        session.add_all(
            League(
                id=league,
                name=f"Made-up League {league}",
                league_type=LeagueType.CLASSIC,
                selected=False,
            )
            for league in (80_000_001, 80_000_002)
        )
        session.add_all(
            stored_rival(80_000_001, entry, chips_used=chips)
            for entry, chips in zip(rivals, stored_before, strict=True)
        )
        # Rivals of another league, one of them a rival in this one too.
        session.add_all(
            stored_rival(80_000_002, entry, chips_used=[{"name": "3xc", "event": 2}])
            for entry in (90_000_002, 90_000_004)
        )

    def answer(entry: int, chips: list[tuple[str, int]]) -> None:
        data = fpl("entry-90000001-history")
        data["chips"] = [
            {"name": name, "time": "2026-12-19T07:01:21.865842Z", "event": event}
            | {"made_up_field": 1}
            for name, event in chips
        ]
        data["made_up_field"] = {}
        offline_fpl.answer(history_url(entry), httpx2.Response(200, json=data))

    def chips_of(league: int = 80_000_001) -> dict[int, list[tuple[str, int]]]:
        query = select(Rival.entry_id, Rival.chips_used).where(
            Rival.league_id == league
        )
        with session_factory() as session:
            return {
                entry: sorted((chip["name"], chip["event"]) for chip in chips)
                for entry, chips in session.execute(query)
            }

    def other_league() -> list[Any]:
        query = select(Rival.__table__).where(Rival.league_id == 80_000_002)
        with session_factory() as session:
            return session.execute(query.order_by(Rival.entry_id)).all()

    def row() -> list[Any]:
        query = select(CollectorSnapshot.__table__).where(
            CollectorSnapshot.name == "rival-chips"
        )
        with session_factory() as session:
            return session.execute(query).all()

    def requested(since: int = 0) -> list[str]:
        return [str(r.url) for r in offline_fpl.requests[since:]]

    def select_league(league: int) -> None:
        with session_factory.begin() as session:
            assert choose_league(session, league)

    first_time = datetime(2027, 1, 5, 9, 0, tzinfo=UTC)
    now = first_time
    app.dependency_overrides[current_time] = lambda: now
    app.include_router(router)
    untouched = other_league()

    # A failure of the collector is to show as the answer's status.
    with TestClient(app, raise_server_exceptions=False) as client:
        # No league is selected.
        before = chips_of()
        assert client.post("/test/collect/rival-chips").status_code == 200
        assert requested() == []
        assert (chips_of(), row()) == (before, [])

        # A chip of each half can be the same one.
        first = {
            90_000_001: sorted(recorded),
            90_000_002: [],
            90_000_003: [("wildcard", 3), ("wildcard", 21)],
        }
        for entry, chips in first.items():
            answer(entry, chips)
        select_league(80_000_001)
        assert client.post("/test/collect/rival-chips").status_code == 200
        assert sorted(requested()) == [history_url(entry) for entry in rivals]
        assert chips_of() == first
        assert collected(session_factory, "rival-chips") == (
            first_time,
            CollectorStatus.OK,
        )
        assert other_league() == untouched

        # The request that came last now fails, after the others have answered.
        order = requested()
        entry_at = {history_url(entry): entry for entry in rivals}
        last = entry_at[order[-1]]
        second = {entry: [("bboost", 6 + place)] for place, entry in enumerate(rivals)}
        for entry, chips in second.items():
            answer(entry, chips)
        offline_fpl.answer(order[-1], httpx2.Response(403, json={"detail": "No."}))
        before_row, sent = row(), len(offline_fpl.requests)
        now = datetime(2027, 1, 12, 9, 0, tzinfo=UTC)
        assert client.post("/test/collect/rival-chips").status_code == 502
        arrived = requested(sent)
        arrived = [entry_at[url] for url in arrived[: arrived.index(order[-1])]]
        assert arrived
        assert chips_of() == first | {entry: second[entry] for entry in arrived}
        assert row() == before_row

        # While FPL answers, another league is selected, or none is any more. What
        # the collector then answers is left open.
        third = {entry: [("3xc", 10 + place)] for place, entry in enumerate(rivals)}
        for entry, chips in third.items():
            answer(entry, chips)
        for change in ("another league", "no league"):
            select_league(80_000_001)
            hold = offline_fpl.hold(order[-1])
            with ThreadPoolExecutor() as threads:
                try:
                    collecting = threads.submit(
                        client.post, "/test/collect/rival-chips"
                    )
                    assert hold.arrived.wait(5)
                    # No transaction is held meanwhile: this one can write.
                    with session_factory.begin() as session:
                        if change == "another league":
                            assert choose_league(session, 80_000_002)
                        else:
                            session.execute(update(League).values(selected=False))
                finally:
                    hold.release()
                collecting.result()
            assert chips_of()[last] == first[last]
            assert row() == []
            assert other_league() == untouched

        # A rival is removed while FPL answers for them.
        select_league(80_000_001)
        now = datetime(2027, 1, 19, 9, 0, tzinfo=UTC)
        hold = offline_fpl.hold(order[-1])
        with ThreadPoolExecutor() as threads:
            try:
                collecting = threads.submit(client.post, "/test/collect/rival-chips")
                assert hold.arrived.wait(5)
                with session_factory.begin() as session:
                    session.execute(
                        delete(Rival).where(
                            Rival.league_id == 80_000_001, Rival.entry_id == last
                        )
                    )
            finally:
                hold.release()
            assert collecting.result().status_code == 200
        assert chips_of() == {e: chips for e, chips in third.items() if e != last}
        assert collected(session_factory, "rival-chips") == (now, CollectorStatus.OK)
        assert other_league() == untouched

        # Another league is selected while the first history is awaited, and the
        # first one again before a collection that went on would end.
        for entry in rivals:
            answer(entry, [("freehit", 12)])
        kept = chips_of()
        first_hold = offline_fpl.hold(order[0])
        next_hold = offline_fpl.hold(order[1])
        sent = len(offline_fpl.requests)
        with ThreadPoolExecutor() as threads:
            try:
                collecting = threads.submit(client.post, "/test/collect/rival-chips")
                assert first_hold.arrived.wait(5)
                select_league(80_000_002)
                first_hold.release()
                # Until the collection ends, or asks for another history.
                while not collecting.done() and not next_hold.arrived.wait(0.01):
                    pass
                select_league(80_000_001)
            finally:
                first_hold.release()
                next_hold.release()
            collecting.result()
        assert requested(sent) == [order[0]]
        assert row() == []
        assert chips_of() == kept


def test_a_rival_without_a_history_does_not_stop_the_chips_of_the_others(
    app, offline_fpl, fpl, session_factory
):
    known = [{"name": "wildcard", "event": 3}]
    # What FPL answers for an entry it does not have, or has only just made.
    offline_fpl.answer(
        history_url(90_000_002),
        httpx2.Response(404, json={"detail": "No Entry matches the given query."}),
    )
    offline_fpl.answer(
        history_url(90_000_003),
        httpx2.Response(200, json=fpl("entry-90000001-history")),
    )
    with session_factory.begin() as session:
        session.add(
            League(
                id=80_000_001,
                name="Made-up League",
                league_type=LeagueType.CLASSIC,
                selected=True,
            )
        )
        session.add_all(
            stored_rival(80_000_001, entry, chips_used=known)
            for entry in (90_000_001, 90_000_002, 90_000_003)
        )
    now = datetime(2027, 1, 5, 9, 0, tzinfo=UTC)
    app.dependency_overrides[current_time] = lambda: now
    app.include_router(router)

    # A failure of the collector is to show as the answer's status.
    with TestClient(app, raise_server_exceptions=False) as client:
        assert client.post("/test/collect/rival-chips").status_code == 200

    assert collected(session_factory, "rival-chips") == (now, CollectorStatus.OK)
    played = [
        {"name": chip["name"], "event": chip["event"]}
        for chip in fpl("entry-90000001-history")["chips"]
    ]
    with session_factory() as session:
        chips = {r.entry_id: r.chips_used for r in session.scalars(select(Rival))}
    assert chips == {90_000_001: played, 90_000_002: known, 90_000_003: played}


def test_chip_histories_are_not_marked_collected_for_a_league_without_rivals(
    app, offline_fpl, session_factory
):
    with session_factory.begin() as session:
        session.add_all(
            League(
                id=league,
                name=f"Made-up League {league}",
                league_type=LeagueType.CLASSIC,
                # The standings of the selected league are not collected yet.
                selected=league == 80_000_001,
            )
            for league in (80_000_001, 80_000_002)
        )
        session.add(stored_rival(80_000_002, 90_000_002))
    now = datetime(2027, 1, 5, 9, 0, tzinfo=UTC)
    app.dependency_overrides[current_time] = lambda: now
    app.include_router(router)

    def row() -> list[Any]:
        query = select(CollectorSnapshot.__table__).where(
            CollectorSnapshot.name == "rival-chips"
        )
        with session_factory() as session:
            return session.execute(query).all()

    with TestClient(app) as client:
        client.post("/test/collect/rival-chips").raise_for_status()
        assert offline_fpl.requests == []
        assert row() == []

        # One rival is enough to collect.
        with session_factory.begin() as session:
            session.add(stored_rival(80_000_001, 90_000_001))
        client.post("/test/collect/rival-chips").raise_for_status()
        assert collected(session_factory, "rival-chips") == (now, CollectorStatus.OK)
