from fastapi import APIRouter
from pydantic import AwareDatetime, BaseModel, ConfigDict, computed_field
from sqlalchemy import select

from app.db import ReadSessionDep
from app.domain.rules.season_2026_27 import GameweekStatus, gameweek_status
from app.fpl.models import Gameweek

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


@router.get("/gameweeks")
def list_gameweeks(session: ReadSessionDep) -> list[GameweekOut]:
    return [
        GameweekOut.model_validate(gameweek)
        for gameweek in session.scalars(select(Gameweek).order_by(Gameweek.id))
    ]
