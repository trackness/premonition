from typing import Literal

from fastapi import APIRouter
from pydantic import AwareDatetime, BaseModel, ConfigDict, computed_field
from sqlalchemy import select

from app.db import ReadSessionDep
from app.domain.rules.season_2026_27 import GameweekStatus, gameweek_status
from app.fpl.freshness import Collection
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


class CollectedOut[Item](BaseModel):
    state: Literal["not_synced", "ok"]
    items: list[Item]
    fetched_at: AwareDatetime | None
    stale: bool


@router.get("/gameweeks")
def list_gameweeks(session: ReadSessionDep) -> CollectedOut[GameweekOut]:
    snapshot = session.get(CollectorSnapshot, Collection.BOOTSTRAP_STATIC)
    fetched_at = snapshot.fetched_at if snapshot else None
    return CollectedOut(
        state="ok" if fetched_at else "not_synced",
        items=[
            GameweekOut.model_validate(gameweek)
            for gameweek in session.scalars(select(Gameweek).order_by(Gameweek.id))
        ]
        if fetched_at
        else [],
        fetched_at=fetched_at,
        stale=False,
    )
