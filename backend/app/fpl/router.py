from datetime import datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import AwareDatetime, BaseModel, ConfigDict, computed_field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import ReadSessionDep
from app.domain.rules.season_2026_27 import GameweekStatus, gameweek_status
from app.fpl.freshness import (
    Collection,
    CurrentOrNext,
    current_and_next,
    current_time,
    is_stale,
)
from app.fpl.models import Gameweek, League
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


@router.get("/gameweeks")
def list_gameweeks(session: ReadSessionDep, now: NowDep) -> CollectedOut[GameweekOut]:
    snapshot = session.get(CollectorSnapshot, Collection.BOOTSTRAP_STATIC)
    fetched_at = snapshot.fetched_at if snapshot else None
    gameweeks = (
        session.scalars(select(Gameweek).order_by(Gameweek.id)).all()
        if fetched_at is not None
        else []
    )
    return CollectedOut(
        state=collection_state(session, fetched_at),
        items=[GameweekOut.model_validate(gameweek) for gameweek in gameweeks],
        fetched_at=fetched_at,
        stale=fetched_at is not None
        and is_stale(
            fetched_at,
            now,
            [gameweek.deadline_time for gameweek in gameweeks],
            GAMEWEEKS_TTL,
            GAMEWEEKS_DEADLINE_TTL,
        ),
        note=refresh_note(snapshot),
    )


@router.get("/gameweeks/current-and-next")
def list_current_and_next_gameweeks(
    session: ReadSessionDep, now: NowDep
) -> CollectedOut[CurrentOrNextGameweekOut]:
    listed = list_gameweeks(session, now)
    return CollectedOut(
        state=listed.state,
        items=[
            CurrentOrNextGameweekOut(which=which, **gameweek.model_dump())
            for which, gameweek in current_and_next(listed.items, now)
        ],
        fetched_at=listed.fetched_at,
        stale=listed.stale,
        note=listed.note,
    )


class LeagueOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    member_count: int | None
    entry_rank: int | None
    selected: bool


@router.get("/leagues")
def list_leagues(session: ReadSessionDep, now: NowDep) -> CollectedOut[LeagueOut]:
    snapshot = session.get(CollectorSnapshot, Collection.ENTRY_LEAGUES)
    fetched_at = snapshot.fetched_at if snapshot else None
    return CollectedOut(
        state=collection_state(session, fetched_at),
        items=[
            LeagueOut.model_validate(league)
            for league in session.scalars(select(League))
        ],
        fetched_at=fetched_at,
        stale=fetched_at is not None
        and is_stale(
            fetched_at,
            now,
            session.scalars(select(Gameweek.deadline_time)),
            LEAGUES_TTL,
            LEAGUES_DEADLINE_TTL,
        ),
        note=refresh_note(snapshot),
    )
