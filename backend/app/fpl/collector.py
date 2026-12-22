from datetime import datetime
from typing import Any, Protocol

from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session, sessionmaker

from app.fpl.client import FplClient
from app.fpl.freshness import Collection
from app.fpl.models import Gameweek, Player, Team
from app.sync.models import CollectorSnapshot, CollectorStatus

BOOTSTRAP_STATIC_URL = "https://fantasy.premierleague.com/api/bootstrap-static/"


class SignalCollector(Protocol):
    async def collect(self, now: datetime) -> None:
        """Fetch a signal and store it as collected at `now`."""


class BootstrapStaticCollector:
    """Collects FPL's gameweeks, clubs and players from `bootstrap-static/`."""

    def __init__(self, fpl: FplClient, session_factory: sessionmaker[Session]) -> None:
        self._fpl = fpl
        self._session_factory = session_factory

    async def collect(self, now: datetime) -> None:
        response = await self._fpl.get_with_retries(BOOTSTRAP_STATIC_URL)
        await run_in_threadpool(self._store, response.json(), now)

    def _store(self, data: dict[str, Any], now: datetime) -> None:
        with self._session_factory.begin() as session:
            for event in data["events"]:
                session.merge(
                    Gameweek(
                        id=event["id"],
                        name=event["name"],
                        deadline_time=datetime.fromisoformat(event["deadline_time"]),
                        is_current=event["is_current"],
                        is_next=event["is_next"],
                        finished=event["finished"],
                        data_checked=event["data_checked"],
                    )
                )
            for team in data["teams"]:
                session.merge(
                    Team(
                        id=team["id"],
                        name=team["name"],
                        short_name=team["short_name"],
                    )
                )
            for element in data["elements"]:
                news_added = element["news_added"]
                session.merge(
                    Player(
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
                )
            session.merge(
                CollectorSnapshot(
                    name=Collection.BOOTSTRAP_STATIC,
                    fetched_at=now,
                    status=CollectorStatus.OK,
                )
            )


class FixturesCollector:
    """Collects FPL's fixtures from `fixtures/`."""

    def __init__(
        self, fpl: FplClient, session_factory: sessionmaker[Session]
    ) -> None: ...

    async def collect(self, now: datetime) -> None:
        pass
