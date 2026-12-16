from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from app.db import ReadSessionDep
from app.problems import error_responses
from app.projections.models import PlayerProjection, ProjectionSource

router = APIRouter(prefix="/api/projections", tags=["projections"])


class ProjectionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    player_id: int
    gameweek_id: int
    source: ProjectionSource
    expected_minutes: float
    expected_points: float


@router.get("", responses=error_responses(422))
def list_projections(
    gameweek: Annotated[int, Query(ge=1, le=38)], session: ReadSessionDep
) -> list[ProjectionOut]:
    return [
        ProjectionOut.model_validate(projection)
        for projection in session.scalars(
            select(PlayerProjection)
            .where(PlayerProjection.gameweek_id == gameweek)
            .order_by(PlayerProjection.player_id, PlayerProjection.source)
        )
    ]
