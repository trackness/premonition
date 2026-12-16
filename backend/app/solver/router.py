from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import AwareDatetime, BaseModel, ConfigDict
from sqlalchemy import select

from app.db import ReadSessionDep
from app.problems import error_responses
from app.solver.models import SolveRun, SolveStatus

router = APIRouter(prefix="/api/solver", tags=["solver"])


class SolveRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    status: SolveStatus
    created_at: AwareDatetime
    started_at: AwareDatetime | None
    completed_at: AwareDatetime | None


@router.get("/runs", responses=error_responses(422))
def list_solve_runs(
    session: ReadSessionDep, limit: Annotated[int, Query(ge=1, le=100)] = 21
) -> list[SolveRunOut]:
    return [
        SolveRunOut.model_validate(run)
        for run in session.scalars(
            select(SolveRun).order_by(SolveRun.id.desc()).limit(limit)
        )
    ]
