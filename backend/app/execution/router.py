from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import AwareDatetime, BaseModel, ConfigDict
from sqlalchemy import select

from app.db import ReadSessionDep
from app.execution.models import ExecutionAudit, ExecutionOutcome
from app.problems import error_responses

router = APIRouter(prefix="/api/execution", tags=["execution"])


class ExecutionAuditOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    idempotency_key: str
    gameweek_id: int
    remote_user: str | None
    dry_run: bool
    outcome: ExecutionOutcome
    detail: str | None
    created_at: AwareDatetime


@router.get("/audit", responses=error_responses(422))
def list_execution_audit(
    session: ReadSessionDep, limit: Annotated[int, Query(ge=1, le=100)] = 51
) -> list[ExecutionAuditOut]:
    return [
        ExecutionAuditOut.model_validate(entry)
        for entry in session.scalars(
            select(ExecutionAudit).order_by(ExecutionAudit.id.desc()).limit(limit)
        )
    ]
