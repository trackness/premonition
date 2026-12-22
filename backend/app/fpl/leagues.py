from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime
from typing import Any, NamedTuple

from fastapi.concurrency import run_in_threadpool
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.auth.models import FplCredential
from app.fpl.client import FplClient
from app.fpl.freshness import ENTRY_TTL, Collection
from app.fpl.models import League, LeagueType
from app.sync.models import CollectorSnapshot, CollectorStatus

ENTRY_URL = "https://fantasy.premierleague.com/api/entry/{entry_id}/"
# The collections that are of the selected league.
SELECTED_LEAGUE_COLLECTIONS = (Collection.LEAGUE_STANDINGS, Collection.RIVAL_CHIPS)


async def fetch_entry_leagues(
    fpl: FplClient, entry_id: int | None
) -> list[dict[str, Any]]:
    """The private Classic leagues of an entry, as FPL sends them."""
    response = await fpl.get_with_retries(ENTRY_URL.format(entry_id=entry_id))
    response.raise_for_status()
    return [
        league
        for league in response.json()["leagues"]["classic"]
        if league["league_type"] == "x"
    ]


def connected_entry_id(session: Session) -> int | None:
    return session.scalar(select(FplCredential.entry_id))


def selected_league_id(session: Session) -> int | None:
    return session.scalar(select(League.id).where(League.selected))


class Selection(NamedTuple):
    """The connected entry and the selected league: whose the entry's data is."""

    entry_id: int | None
    league_id: int | None


def current_selection(session: Session) -> Selection:
    return Selection(connected_entry_id(session), selected_league_id(session))


@contextmanager
def selection_change(session: Session) -> Generator[None]:
    """Surround a write in `session` that may change the selected league.

    If it does, what was collected for the league selected before no longer
    applies, and its collections are deleted in the same transaction.
    """
    selected_before = selected_league_id(session)
    yield
    if selected_league_id(session) != selected_before:
        session.execute(
            delete(CollectorSnapshot).where(
                CollectorSnapshot.name.in_(SELECTED_LEAGUE_COLLECTIONS)
            )
        )


def choose_league(session: Session, league_id: int) -> bool:
    """Make league `league_id` the only selected one, in the transaction of `session`.

    This is the user's choice, so no left league is named afterwards. Return
    whether the league is listed: if it is not, nothing changes.
    """
    with selection_change(session):
        # Compared here, because the database cannot be asked for an ID of any size.
        if league_id not in session.scalars(select(League.id)).all():
            return False
        session.execute(update(League).values(selected=League.id == league_id))
        session.execute(update(FplCredential).values(cleared_league_name=None))
    return True


def mark_collected(
    session: Session,
    collection: Collection,
    now: datetime,
    expires_at: datetime | None,
) -> None:
    """Mark `collection` as collected at `now`, in the transaction of `session`.

    The data expires at `expires_at`, or never if that is `None`. It belongs in the
    transaction that stores the data: a row written apart could be left without its
    expiry.
    """
    session.merge(
        CollectorSnapshot(
            name=collection,
            fetched_at=now,
            expires_at=expires_at,
            status=CollectorStatus.OK,
            detail=None,
        )
    )


def store_entry_leagues(
    session: Session,
    leagues: list[dict[str, Any]],
    now: datetime,
    expires_at: datetime | None = None,
) -> None:
    """Store `leagues`, collected at `now`, in the transaction of `session`.

    They expire at `expires_at`, or `ENTRY_TTL` after `now` if that is `None`, as when
    an entry is connected: unlike other data, leagues are never stored for good.
    """
    with selection_change(session):
        kept = [league["id"] for league in leagues]
        left_name = session.scalar(
            select(League.name).where(League.selected, League.id.not_in(kept))
        )
        if left_name is not None:
            session.execute(update(FplCredential).values(cleared_league_name=left_name))
        session.execute(delete(League).where(League.id.not_in(kept)))
        selected_id = selected_league_id(session)
        for league in leagues:
            session.merge(
                League(
                    id=league["id"],
                    name=league["name"],
                    league_type=LeagueType.CLASSIC,
                    selected=len(leagues) == 1 or league["id"] == selected_id,
                    member_count=league["rank_count"],
                    entry_rank=league["entry_rank"],
                )
            )
    expires_at = expires_at or now + ENTRY_TTL
    mark_collected(session, Collection.ENTRY_LEAGUES, now, expires_at)


class EntryLeaguesCollector:
    """Collects the private Classic leagues of the connected entry."""

    def __init__(self, fpl: FplClient, session_factory: sessionmaker[Session]) -> None:
        self._fpl = fpl
        self._session_factory = session_factory

    async def collect(self, now: datetime, expires_at: datetime | None = None) -> None:
        entry_id = await run_in_threadpool(self._entry_id)
        if entry_id is None:
            return
        leagues = await fetch_entry_leagues(self._fpl, entry_id)
        await run_in_threadpool(self._store, entry_id, leagues, now, expires_at)

    def _entry_id(self) -> int | None:
        with self._session_factory.begin() as session:
            return connected_entry_id(session)

    def _store(
        self,
        entry_id: int,
        leagues: list[dict[str, Any]],
        now: datetime,
        expires_at: datetime | None,
    ) -> None:
        with self._session_factory.begin() as session:
            # The entry can be disconnected or replaced while FPL answers.
            if connected_entry_id(session) != entry_id:
                return
            store_entry_leagues(session, leagues, now, expires_at)
