from fastapi import APIRouter, HTTPException, Response

from app.problems import error_responses

router = APIRouter(prefix="/api/fixtures", tags=["fixtures"])


@router.get(
    "/demo-season",
    status_code=501,
    response_model=None,
    response_class=Response,
    responses=error_responses(501),
)
def demo_season() -> None:
    raise HTTPException(501)
