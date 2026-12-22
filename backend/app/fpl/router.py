from collections.abc import Callable, Iterable
from datetime import datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, computed_field
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.auth.models import FplCredential
from app.db import ReadSessionDep, SessionDep
from app.domain.rules.season_2026_27 import GameweekStatus, gameweek_status
from app.fpl.freshness import (
    Collection,
    CurrentOrNext,
    current_and_next,
    current_time,
    is_stale,
)
from app.fpl.leagues import selection_change
from app.fpl.models import Gameweek, League
from app.problems import error_responses
from app.sync.models import CollectorSnapshot, CollectorStatus

router = APIRouter(prefix="/api/fpl", tags=["fpl"])

GAMEWEEKS_TTL = timedelta(minutes=30)
GAMEWEEKS_DEADLINE_TTL = timedelta(minutes=5)
LEAGUES_TTL = timedelta(hours=1)
LEAGUES_DEADLINE_TTL = timedelta(minutes=5)

NowDep = Annotated[datetime, Depends(current_time)]


class GameweekOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    deadline_time: AwareDatetime
    finished: bool
    data_checked: bool

    @computed_field
    @property
    def status(self) -> GameweekStatus:
        return gameweek_status(self.data_checked)


class CurrentOrNextGameweekOut(GameweekOut):
    which: CurrentOrNext


CollectionState = Literal["not_synced", "not_collected", "ok"]


class CollectedOut[Item](BaseModel):
    state: CollectionState
    items: list[Item]
    fetched_at: AwareDatetime | None
    stale: bool
    note: str | None


def collection_state(session: Session, fetched_at: datetime | None) -> CollectionState:
    """The state of a collection last fetched at `fetched_at`."""
    if fetched_at is not None:
        return "ok"
    any_fetched = select(CollectorSnapshot).where(
        CollectorSnapshot.fetched_at.is_not(None)
    )
    return "not_collected" if session.scalar(any_fetched) else "not_synced"


def refresh_note(snapshot: CollectorSnapshot | None) -> str | None:
    """The note on a collection whose `collector_snapshot` row is `snapshot`."""
    if snapshot and snapshot.status in (CollectorStatus.FAILED, CollectorStatus.PAUSED):
        return "The last refresh from FPL failed."
    return None


def collected_out[Item](
    session: Session,
    snapshot: CollectorSnapshot | None,
    items: list[Item],
    now: datetime,
    deadlines: Iterable[datetime],
    ttl: timedelta,
    deadline_ttl: timedelta,
) -> CollectedOut[Item]:
    """The answer with the `items` of the collection whose row is `snapshot`.

    `deadlines`, `ttl` and `deadline_ttl` decide its staleness, as for `is_stale`.
    """
    fetched_at = snapshot.fetched_at if snapshot else None
    return CollectedOut(
        state=collection_state(session, fetched_at),
        items=items,
        fetched_at=fetched_at,
        stale=fetched_at is not None
        and is_stale(fetched_at, now, deadlines, ttl, deadline_ttl),
        note=refresh_note(snapshot),
    )


def gameweeks_out[Item](
    session: Session,
    now: datetime,
    items_of: Callable[[list[GameweekOut]], list[Item]],
) -> CollectedOut[Item]:
    """The answer with what `items_of` makes of the collected gameweeks."""
    snapshot = session.get(CollectorSnapshot, Collection.BOOTSTRAP_STATIC)
    gameweeks = (
        [
            GameweekOut.model_validate(gameweek)
            for gameweek in session.scalars(select(Gameweek).order_by(Gameweek.id))
        ]
        if snapshot and snapshot.fetched_at is not None
        else []
    )
    return collected_out(
        session,
        snapshot,
        items_of(gameweeks),
        now,
        [gameweek.deadline_time for gameweek in gameweeks],
        GAMEWEEKS_TTL,
        GAMEWEEKS_DEADLINE_TTL,
    )


@router.get("/gameweeks")
def list_gameweeks(session: ReadSessionDep, now: NowDep) -> CollectedOut[GameweekOut]:
    return gameweeks_out(session, now, list)


@router.get("/gameweeks/current-and-next")
def list_current_and_next_gameweeks(
    session: ReadSessionDep, now: NowDep
) -> CollectedOut[CurrentOrNextGameweekOut]:
    return gameweeks_out(
        session,
        now,
        lambda gameweeks: [
            CurrentOrNextGameweekOut(which=which, **gameweek.model_dump())
            for which, gameweek in current_and_next(gameweeks, now)
        ],
    )


class LeagueOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    member_count: int | None
    entry_rank: int | None
    selected: bool


class LeaguesOut(CollectedOut[LeagueOut]):
    # The selected league the entry has left, until the user chooses one.
    cleared_league_name: str | None


@router.get("/leagues")
def list_leagues(session: ReadSessionDep, now: NowDep) -> LeaguesOut:
    listed = collected_out(
        session,
        session.get(CollectorSnapshot, Collection.ENTRY_LEAGUES),
        [
            LeagueOut.model_validate(league)
            for league in session.scalars(select(League))
        ],
        now,
        session.scalars(select(Gameweek.deadline_time)),
        LEAGUES_TTL,
        LEAGUES_DEADLINE_TTL,
    )
    return LeaguesOut(
        **listed.model_dump(),
        cleared_league_name=session.scalar(select(FplCredential.cleared_league_name)),
    )


@router.put("/leagues/{league_id}/selected", responses=error_responses(404, 422))
def select_league(league_id: int, session: SessionDep) -> None:
    with session.begin(), selection_change(session):
        if session.get(League, league_id) is None:
            raise HTTPException(404)
        session.execute(update(League).values(selected=League.id == league_id))
        session.execute(update(FplCredential).values(cleared_league_name=None))
