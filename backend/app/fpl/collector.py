import asyncio
from collections.abc import Callable, Iterator
from datetime import datetime
from functools import partial
from typing import Any, ClassVar, Protocol

from fastapi.concurrency import run_in_threadpool
from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from app.auth.vault import Vault
from app.db import Base
from app.fpl.client import FplClient
from app.fpl.freshness import Collection, current_and_next
from app.fpl.models import (
    Fixture,
    Gameweek,
    Player,
    PlayerPoints,
    SetPieceNote,
    Team,
)
from app.sync.models import CollectorSnapshot, CollectorStatus

BOOTSTRAP_STATIC_URL = "https://fantasy.premierleague.com/api/bootstrap-static/"
FIXTURES_URL = "https://fantasy.premierleague.com/api/fixtures/"
LIVE_URL = "https://fantasy.premierleague.com/api/event/{gameweek_id}/live/"
SET_PIECE_NOTES_URL = "https://fantasy.premierleague.com/api/team/set-piece-notes/"


class SignalCollector(Protocol):
    async def collect(self, now: datetime) -> None:
        """Fetch a signal and store it as collected at `now`."""


class _FplCollector:
    """The shared part of a collector of FPL data.

    A collector names the collection it marks in `_collection`, and its `collect` calls
    `_collect_from` with the URL to read and what makes rows of the decoded answer.
    Each row is merged: it updates the stored row with its primary key, or is added.
    Stored rows that the answer no longer has are kept. A collector whose rows have no
    key of FPL's, or must go when FPL drops them, also overrides `_delete_replaced`,
    which runs first, in the same transaction.
    """

    _collection: ClassVar[Collection]

    def __init__(self, fpl: FplClient, session_factory: sessionmaker[Session]) -> None:
        self._fpl = fpl
        self._session_factory = session_factory

    async def _collect_from(
        self, url: str, rows: Callable[[Any], Iterator[Base]], now: datetime
    ) -> None:
        """Read `url` and store the `rows` of its answer as collected at `now`.

        Any failure is raised, and leaves what is stored as it was.
        """
        response = await self._fpl.get_with_retries(url)
        response.raise_for_status()
        await run_in_threadpool(self._store, rows(response.json()), now)

    def _delete_replaced(self, session: Session) -> None:
        """Delete the stored rows that the new ones replace rather than update."""

    def _store(self, rows: Iterator[Base], now: datetime) -> None:
        with self._session_factory.begin() as session:
            self._delete_replaced(session)
            for row in rows:
                session.merge(row)
            session.merge(
                CollectorSnapshot(
                    name=self._collection, fetched_at=now, status=CollectorStatus.OK
                )
            )


def _optional_time(text: str | None) -> datetime | None:
    return None if text is None else datetime.fromisoformat(text)


class BootstrapStaticCollector(_FplCollector):
    """Collects FPL's gameweeks, clubs and players from `bootstrap-static/`."""

    _collection = Collection.BOOTSTRAP_STATIC

    async def collect(self, now: datetime) -> None:
        await self._collect_from(BOOTSTRAP_STATIC_URL, self._rows, now)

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


class FixturesCollector(_FplCollector):
    """Collects FPL's fixtures from `fixtures/`."""

    _collection = Collection.FIXTURES

    async def collect(self, now: datetime) -> None:
        await self._collect_from(FIXTURES_URL, self._rows, now)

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


class LivePointsCollector(_FplCollector):
    """Collects the players' points in the current gameweek from `event/{gw}/live/`."""

    _collection = Collection.LIVE_POINTS

    async def collect(self, now: datetime) -> None:
        gameweek, player_ids = await run_in_threadpool(self._read_stored, now)
        if gameweek is None:
            return
        await self._collect_from(
            LIVE_URL.format(gameweek_id=gameweek.id),
            partial(self._rows, gameweek.id, player_ids),
            now,
        )

    def _rows(
        self, gameweek_id: int, player_ids: set[int], data: dict[str, Any]
    ) -> Iterator[Base]:
        for element in data["elements"]:
            # FPL can list a player before `bootstrap-static/` has been collected
            # with him: his points wait until he is stored.
            if element["id"] in player_ids:
                yield PlayerPoints(
                    player_id=element["id"],
                    gameweek_id=gameweek_id,
                    total_points=element["stats"]["total_points"],
                )

    def _read_stored(self, now: datetime) -> tuple[Gameweek | None, set[int]]:
        """The current gameweek at `now`, and the IDs of the stored players."""
        with self._session_factory() as session:
            gameweeks = session.scalars(select(Gameweek)).all()
            player_ids = set(session.scalars(select(Player.id)))
        return dict(current_and_next(gameweeks, now)).get("current"), player_ids


class MyTeamCollector:
    """Collects the connected entry's pending squad from `my-team/{id}/`."""

    def __init__(
        self,
        fpl: FplClient,
        session_factory: sessionmaker[Session],
        vault: Vault,
        lock: asyncio.Lock,
    ) -> None:
        pass

    async def collect(self, now: datetime) -> None:
        pass


class SetPieceNotesCollector(_FplCollector):
    """Collects the clubs' set-piece notes from `team/set-piece-notes/`."""

    _collection = Collection.SET_PIECE_NOTES

    async def collect(self, now: datetime) -> None:
        await self._collect_from(SET_PIECE_NOTES_URL, self._rows, now)

    def _rows(self, data: dict[str, Any]) -> Iterator[Base]:
        for team in data["teams"]:
            for note in team["notes"]:
                yield SetPieceNote(
                    team_id=team["id"],
                    info_message=note["info_message"],
                    source_link=note["source_link"],
                    external_link=note["external_link"],
                )

    def _delete_replaced(self, session: Session) -> None:
        # A note has no ID of FPL's to update it by.
        session.execute(delete(SetPieceNote))
