import copy
from datetime import UTC, datetime
from typing import Annotated, Any

import httpx2
from fastapi import APIRouter, Depends
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import SessionFactoryDep
from app.fpl.client import FplClientDep
from app.fpl.collector import BootstrapStaticCollector, SignalCollector
from app.fpl.freshness import current_time
from app.fpl.models import Gameweek, Player, PlayerPoints, Team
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


def collected(session_factory) -> tuple[datetime | None, CollectorStatus]:
    with session_factory() as session:
        snapshot = session.get_one(CollectorSnapshot, "bootstrap-static")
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
