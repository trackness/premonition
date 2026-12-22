from abc import ABC, abstractmethod
from collections.abc import Iterator
from datetime import datetime
from typing import Any, ClassVar, Protocol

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


class _FplRowsCollector(ABC):
    """Stores the rows of one FPL answer and marks its collection as collected."""

    _collection: ClassVar[Collection]
    _url: ClassVar[str]

    def __init__(self, fpl: FplClient, session_factory: sessionmaker[Session]) -> None:
        self._fpl = fpl
        self._session_factory = session_factory

    async def collect(self, now: datetime) -> None:
        response = await self._fpl.get_with_retries(self._url)
        await run_in_threadpool(self._store, self._rows(response.json()), now)

    @abstractmethod
    def _rows(self, data: Any) -> Iterator[Base]:
        """The rows that `data`, the decoded answer, holds."""

    def _store(self, rows: Iterator[Base], now: datetime) -> None:
        with self._session_factory.begin() as session:
            for row in rows:
                session.merge(row)
            session.merge(
                CollectorSnapshot(
                    name=self._collection, fetched_at=now, status=CollectorStatus.OK
                )
            )


def _optional_time(text: str | None) -> datetime | None:
    return None if text is None else datetime.fromisoformat(text)


class BootstrapStaticCollector(_FplRowsCollector):
    """Collects FPL's gameweeks, clubs and players from `bootstrap-static/`."""

    _collection = Collection.BOOTSTRAP_STATIC
    _url = BOOTSTRAP_STATIC_URL

    def _rows(self, data: dict[str, Any]) -> Iterator[Base]:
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
            yield Player(
                id=element["id"],
                team_id=element["team"],
                position=element["element_type"],
                web_name=element["web_name"],
                now_cost=element["now_cost"],
                status=element["status"],
                news=element["news"],
                news_added=_optional_time(element["news_added"]),
                yellow_cards=element["yellow_cards"],
            )


class FixturesCollector(_FplRowsCollector):
    """Collects FPL's fixtures from `fixtures/`."""

    _collection = Collection.FIXTURES
    _url = FIXTURES_URL

    def _rows(self, data: list[dict[str, Any]]) -> Iterator[Base]:
        for fixture in data:
            yield Fixture(
                id=fixture["id"],
                gameweek_id=fixture["event"],
                team_h_id=fixture["team_h"],
                team_a_id=fixture["team_a"],
                kickoff_time=_optional_time(fixture["kickoff_time"]),
                # FPL sends null while a fixture has no kick-off time.
                started=bool(fixture["started"]),
                finished_provisional=fixture["finished_provisional"],
                finished=fixture["finished"],
            )


class LivePointsCollector:
    """Collects the players' points in the current gameweek from `event/{gw}/live/`."""

    def __init__(
        self, fpl: FplClient, session_factory: sessionmaker[Session]
    ) -> None: ...

    async def collect(self, now: datetime) -> None:
        pass
