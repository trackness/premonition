from fastapi import APIRouter
from fastapi.concurrency import run_in_threadpool
from pydantic import AwareDatetime, BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.auth.keep_alive import RefreshLockDep
from app.auth.vault import VaultDep
from app.db import ReadSessionDep, SessionFactoryDep
from app.fpl.client import FplClientDep
from app.scheduler.jobs import ClockDep
from app.sync.models import CollectorSnapshot, CollectorStatus
from app.sync.runner import SyncGuardDep, collect_due

router = APIRouter(prefix="/api/sync", tags=["sync"])


class CollectorSnapshotOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str
    fetched_at: AwareDatetime | None
    expires_at: AwareDatetime | None
    status: CollectorStatus
    detail: str | None


def _snapshots_after_sync(
    session_factory: sessionmaker[Session],
) -> list[CollectorSnapshotOut]:
    with session_factory.begin() as session:
        return list_collector_snapshots(session)


@router.post("")
async def sync_now(
    fpl: FplClientDep,
    session_factory: SessionFactoryDep,
    clock: ClockDep,
    guard: SyncGuardDep,
    vault: VaultDep,
    lock: RefreshLockDep,
) -> list[CollectorSnapshotOut]:
    await collect_due(fpl, session_factory, clock, guard, vault, lock, everything=True)
    return await run_in_threadpool(_snapshots_after_sync, session_factory)


@router.get("/collectors")
def list_collector_snapshots(session: ReadSessionDep) -> list[CollectorSnapshotOut]:
    return [
        CollectorSnapshotOut.model_validate(snapshot)
        for snapshot in session.scalars(
            select(CollectorSnapshot).order_by(CollectorSnapshot.name)
        )
    ]
