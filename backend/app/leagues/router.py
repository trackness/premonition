from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from app.auth.models import FplCredential
from app.db import ReadSessionDep, SessionDep
from app.fpl.collected import CollectedOut, collected_out
from app.fpl.freshness import (
    ENTRY_DEADLINE_TTL,
    ENTRY_TTL,
    Collection,
    NowDep,
    ttl_at,
)
from app.fpl.models import Gameweek
from app.leagues.models import League
from app.leagues.selection import choose_league
from app.problems import error_responses
from app.sync.models import CollectorSnapshot

router = APIRouter(prefix="/api/fpl/leagues", tags=["leagues"])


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


@router.get("")
def list_leagues(session: ReadSessionDep, now: NowDep) -> LeaguesOut:
    deadlines = session.scalars(select(Gameweek.deadline_time))
    listed = collected_out(
        session,
        session.get(CollectorSnapshot, Collection.ENTRY_LEAGUES),
        [
            LeagueOut.model_validate(league)
            for league in session.scalars(select(League).order_by(League.id))
        ],
        now,
        ttl_at(now, deadlines, ENTRY_TTL, ENTRY_DEADLINE_TTL),
    )
    return LeaguesOut(
        **listed.model_dump(),
        cleared_league_name=session.scalar(select(FplCredential.cleared_league_name)),
    )


@router.put("/{league_id}/selected", responses=error_responses(404, 422))
def select_league(league_id: int, session: SessionDep) -> None:
    with session.begin():
        if not choose_league(session, league_id):
            raise HTTPException(404)
