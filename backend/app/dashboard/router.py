from fastapi import APIRouter
from pydantic import AwareDatetime, BaseModel, ConfigDict
from sqlalchemy import select

from app.auth.vault import VaultDep, VaultStatus
from app.db import ReadSessionDep
from app.fpl.models import Gameweek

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
def dashboard_summary(vault: VaultDep, session: ReadSessionDep) -> DashboardSummary:
    next_gameweek = session.scalar(select(Gameweek).where(Gameweek.is_next))
    return DashboardSummary(
        next_gameweek=(
            GameweekRef.model_validate(next_gameweek) if next_gameweek else None
        ),
        vault_status=vault.status,
    )
