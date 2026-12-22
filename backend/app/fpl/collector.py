from collections.abc import Iterable, Iterator
from datetime import datetime
from typing import Any, Protocol

from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session, sessionmaker

from app.db import Base
from app.fpl.client import FplClient
from app.fpl.freshness import Collection
from app.fpl.models import Fixture, Gameweek, Player, Team
from app.sync.models import CollectorSnapshot, CollectorStatus

BOOTSTRAP_STATIC_URL = "https://fantasy.premierleague.com/api/bootstrap-static/"
FIXTURES_URL = "https://fantasy.premierleague.com/api/fixtures/"


class SignalCollector(Protocol):
    async def collect(self, now: datetime) -> None:
        """Fetch a signal and store it as collected at `now`."""


def _store(
    session_factory: sessionmaker[Session],
    collection: Collection,
    rows: Iterable[Base],
    now: datetime,
) -> None:
    """Store `rows` and mark `collection` as collected at `now`, in one transaction."""
    with session_factory.begin() as session:
        for row in rows:
            session.merge(row)
        session.merge(
            CollectorSnapshot(
                name=collection, fetched_at=now, status=CollectorStatus.OK
            )
        )


def _bootstrap_static_rows(data: dict[str, Any]) -> Iterator[Base]:
    for event in data["events"]:
        yield Gameweek(
            id=event["id"],
            name=event["name"],
            deadline_time=datetime.fromisoformat(event["deadline_time"]),
            is_current=event["is_current"],
            is_next=event["is_next"],
            finished=event["finished"],
            data_checked=event["data_checked"],
        )
    for team in data["teams"]:
        yield Team(id=team["id"], name=team["name"], short_name=team["short_name"])
    for element in data["elements"]:
        news_added = element["news_added"]
        yield Player(
            id=element["id"],
            team_id=element["team"],
            position=element["element_type"],
            web_name=element["web_name"],
            now_cost=element["now_cost"],
            status=element["status"],
            news=element["news"],
            news_added=news_added and datetime.fromisoformat(news_added),
            yellow_cards=element["yellow_cards"],
        )


def _fixture_rows(data: list[dict[str, Any]]) -> Iterator[Base]:
    for fixture in data:
        kickoff_time = fixture["kickoff_time"]
        yield Fixture(
            id=fixture["id"],
            gameweek_id=fixture["event"],
            team_h_id=fixture["team_h"],
            team_a_id=fixture["team_a"],
            kickoff_time=kickoff_time and datetime.fromisoformat(kickoff_time),
            # FPL sends null while a fixture has no kick-off time.
            started=bool(fixture["started"]),
            finished_provisional=fixture["finished_provisional"],
            finished=fixture["finished"],
        )


class BootstrapStaticCollector:
    """Collects FPL's gameweeks, clubs and players from `bootstrap-static/`."""

    def __init__(self, fpl: FplClient, session_factory: sessionmaker[Session]) -> None:
        self._fpl = fpl
        self._session_factory = session_factory

    async def collect(self, now: datetime) -> None:
        response = await self._fpl.get_with_retries(BOOTSTRAP_STATIC_URL)
        await run_in_threadpool(
            _store,
            self._session_factory,
            Collection.BOOTSTRAP_STATIC,
            _bootstrap_static_rows(response.json()),
            now,
        )


class FixturesCollector:
    """Collects FPL's fixtures from `fixtures/`."""

    def __init__(self, fpl: FplClient, session_factory: sessionmaker[Session]) -> None:
        self._fpl = fpl
        self._session_factory = session_factory

    async def collect(self, now: datetime) -> None:
        response = await self._fpl.get_with_retries(FIXTURES_URL)
        await run_in_threadpool(
            _store,
            self._session_factory,
            Collection.FIXTURES,
            _fixture_rows(response.json()),
            now,
        )
