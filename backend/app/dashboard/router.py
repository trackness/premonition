from fastapi import APIRouter
from pydantic import AwareDatetime, BaseModel, ConfigDict

from app.auth.vault import VaultDep, VaultStatus
from app.db import ReadSessionDep
from app.fpl.freshness import NowDep, stored_current_and_next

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
    next_gameweek = stored_current_and_next(session, now).get("next")
    return DashboardSummary(
        next_gameweek=(
            GameweekRef.model_validate(next_gameweek) if next_gameweek else None
        ),
        vault_status=vault.status,
    )
