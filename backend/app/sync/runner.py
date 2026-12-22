from collections.abc import Callable
from datetime import datetime

import structlog
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.fpl.client import FplClient
from app.fpl.collector import BootstrapStaticCollector, FixturesCollector
from app.fpl.freshness import Collection, is_stale
from app.fpl.router import GAMEWEEKS_TTL
from app.sync.models import CollectorSnapshot, CollectorStatus

logger = structlog.get_logger(__name__)

# In this order: fixtures refer to the gameweeks and clubs.
_COLLECTORS = (
    (Collection.BOOTSTRAP_STATIC, BootstrapStaticCollector),
    (Collection.FIXTURES, FixturesCollector),
)


def _is_due(
    session_factory: sessionmaker[Session], collection: Collection, now: datetime
) -> bool:
    with session_factory.begin() as session:
        fetched_at = session.scalar(
            select(CollectorSnapshot.fetched_at).where(
                CollectorSnapshot.name == collection
            )
        )
    return fetched_at is None or is_stale(
        fetched_at, now, (), GAMEWEEKS_TTL, GAMEWEEKS_TTL
    )


def _record(session_factory: sessionmaker[Session], changes: CollectorSnapshot) -> None:
    """Write what `changes` sets to its collection's row, and leave the rest of it."""
    with session_factory.begin() as session:
        session.merge(changes)


async def collect_due(
    fpl: FplClient,
    session_factory: sessionmaker[Session],
    clock: Callable[[], datetime],
) -> None:
    """Collect whichever of FPL's public data is due."""
    now = clock()
    for collection, collector in _COLLECTORS:
        if await run_in_threadpool(_is_due, session_factory, collection, now):
            try:
                await collector(fpl, session_factory).collect(now)
            except Exception:
                # Not raised, so that the run goes on to the next collection.
                logger.exception("collection failed", collection=collection.value)
                failure = CollectorSnapshot(
                    name=collection,
                    status=CollectorStatus.FAILED,
                    # Shown to the user, so without what the error says: it holds URLs.
                    detail="The data could not be collected from FPL.",
                )
                await run_in_threadpool(_record, session_factory, failure)
            else:
                success = CollectorSnapshot(
                    name=collection, expires_at=now + GAMEWEEKS_TTL, detail=None
                )
                await run_in_threadpool(_record, session_factory, success)
