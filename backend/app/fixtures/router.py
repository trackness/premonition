from fastapi import APIRouter, HTTPException

from app.problems import error_responses

router = APIRouter(prefix="/api/fixtures", tags=["fixtures"])


@router.get("/demo-season", responses=error_responses(501))
def demo_season() -> None:
    raise HTTPException(501, "The demo season is not available yet.")
