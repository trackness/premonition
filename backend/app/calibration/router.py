from fastapi import APIRouter
from pydantic import AwareDatetime, BaseModel, ConfigDict
from sqlalchemy import select

from app.calibration.models import CalibrationEntry
from app.db import ReadSessionDep

router = APIRouter(prefix="/api/calibration", tags=["calibration"])


class CalibrationEntryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    gameweek_id: int
    projected_points: float
    actual_points: float
    rmse: float
    regret: float
    recorded_at: AwareDatetime


@router.get("/ledger")
def list_calibration_ledger(session: ReadSessionDep) -> list[CalibrationEntryOut]:
    return [
        CalibrationEntryOut.model_validate(entry)
        for entry in session.scalars(
            select(CalibrationEntry).order_by(CalibrationEntry.gameweek_id)
        )
    ]
