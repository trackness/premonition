from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from app.automation.models import RuleAction, ScheduledRule
from app.db import ReadSessionDep

router = APIRouter(prefix="/api/automation", tags=["automation"])


class ScheduledRuleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    offset_minutes: int
    action: RuleAction
    enabled: bool


@router.get("/rules")
def list_scheduled_rules(session: ReadSessionDep) -> list[ScheduledRuleOut]:
    return [
        ScheduledRuleOut.model_validate(rule)
        for rule in session.scalars(select(ScheduledRule).order_by(ScheduledRule.id))
    ]
