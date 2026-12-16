from fastapi import APIRouter

router = APIRouter(prefix="/api/fpl", tags=["fpl"])


@router.get("/gameweeks")
def list_gameweeks() -> list[None]:
    return []
