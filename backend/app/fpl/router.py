from collections.abc import Callable
from datetime import datetime

from fastapi import APIRouter
from pydantic import AwareDatetime, BaseModel, ConfigDict, computed_field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import ReadSessionDep
from app.domain.rules.season_2026_27 import GameweekStatus, gameweek_status
from app.fpl.collected import CollectedOut, collected_out
from app.fpl.freshness import (
    GAMEWEEKS_DEADLINE_TTL,
    GAMEWEEKS_TTL,
    Collection,
    CurrentOrNext,
    NowDep,
    current_and_next,
    ttl_at,
)
from app.fpl.models import Gameweek
from app.sync.models import CollectorSnapshot

router = APIRouter(prefix="/api/fpl", tags=["fpl"])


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
    deadlines = [gameweek.deadline_time for gameweek in gameweeks]
    ttl = ttl_at(now, deadlines, GAMEWEEKS_TTL, GAMEWEEKS_DEADLINE_TTL)
    return collected_out(session, snapshot, items_of(gameweeks), now, ttl)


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
