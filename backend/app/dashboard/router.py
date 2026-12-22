from fastapi import APIRouter
from pydantic import AwareDatetime, BaseModel, ConfigDict
from sqlalchemy import select

from app.auth.vault import VaultDep, VaultStatus
from app.db import ReadSessionDep
from app.fpl.freshness import current_and_next
from app.fpl.models import Gameweek
from app.fpl.router import NowDep

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])


class GameweekRef(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    deadline_time: AwareDatetime


class DashboardSummary(BaseModel):
    next_gameweek: GameweekRef | None
    vault_status: VaultStatus


@router.get("/summary")
def dashboard_summary(
    vault: VaultDep, session: ReadSessionDep, now: NowDep
) -> DashboardSummary:
    gameweeks = session.scalars(select(Gameweek)).all()
    next_gameweek = dict(current_and_next(gameweeks, now)).get("next")
    return DashboardSummary(
        next_gameweek=(
            GameweekRef.model_validate(next_gameweek) if next_gameweek else None
        ),
        vault_status=vault.status,
    )
