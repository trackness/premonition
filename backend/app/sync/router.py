from fastapi import APIRouter
from pydantic import AwareDatetime, BaseModel, ConfigDict
from sqlalchemy import select

from app.db import ReadSessionDep
from app.sync.models import CollectorSnapshot, CollectorStatus

router = APIRouter(prefix="/api/sync", tags=["sync"])


class CollectorSnapshotOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str
    fetched_at: AwareDatetime | None
    expires_at: AwareDatetime | None
    status: CollectorStatus
    detail: str | None


@router.post("")
def sync_now() -> list[CollectorSnapshotOut]:
    return []


@router.get("/collectors")
def list_collector_snapshots(session: ReadSessionDep) -> list[CollectorSnapshotOut]:
    return [
        CollectorSnapshotOut.model_validate(snapshot)
        for snapshot in session.scalars(
            select(CollectorSnapshot).order_by(CollectorSnapshot.name)
        )
    ]
