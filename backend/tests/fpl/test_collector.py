import copy
from datetime import UTC, datetime
from typing import Annotated, Any

import httpx2
from fastapi import APIRouter, Depends
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import SessionFactoryDep
from app.fpl.client import FplClientDep
from app.fpl.collector import (
    BootstrapStaticCollector,
    FixturesCollector,
    LivePointsCollector,
    SetPieceNotesCollector,
    SignalCollector,
)
from app.fpl.freshness import current_time
from app.fpl.models import (
    Fixture,
    Gameweek,
    Player,
    PlayerPoints,
    SetPieceNote,
    Team,
)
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
