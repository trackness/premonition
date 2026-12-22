from collections.abc import Callable
from datetime import datetime, timedelta

import structlog
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.fpl.client import FplClient
from app.fpl.collector import (
    BootstrapStaticCollector,
    FixturesCollector,
    LivePointsCollector,
    SetPieceNotesCollector,
)
from app.fpl.freshness import (
    GAMEWEEKS_TTL,
    LIVE_POINTS_TTL,
    SET_PIECE_NOTES_TTL,
    Collection,
    current_and_next,
    is_stale,
)
from app.fpl.models import Fixture, Gameweek
from app.sync.models import CollectorSnapshot, CollectorStatus

logger = structlog.get_logger(__name__)

# Each with its TTL. In this order: fixtures refer to the gameweeks and clubs,
# set-piece notes to the clubs, and live points to the gameweeks and players. The
# fixtures also say whether a match is in play.
_COLLECTORS = (
    (Collection.BOOTSTRAP_STATIC, BootstrapStaticCollector, GAMEWEEKS_TTL),
    (Collection.FIXTURES, FixturesCollector, GAMEWEEKS_TTL),
    (Collection.SET_PIECE_NOTES, SetPieceNotesCollector, SET_PIECE_NOTES_TTL),
    (Collection.LIVE_POINTS, LivePointsCollector, LIVE_POINTS_TTL),
)


def _match_in_play(session: Session, now: datetime) -> bool:
    """Whether a match of the current gameweek at `now` is in play."""
    gameweeks = session.scalars(select(Gameweek)).all()
    current = dict(current_and_next(gameweeks, now)).get("current")
    if current is None:
        return False
    in_play = select(Fixture.id).where(
        Fixture.gameweek_id == current.id,
        Fixture.kickoff_time <= now,
        Fixture.finished_provisional.is_(False),
    )
    return session.scalar(in_play) is not None


def _is_due(
    session_factory: sessionmaker[Session],
    collection: Collection,
    now: datetime,
    ttl: timedelta,
) -> bool:
    with session_factory.begin() as session:
        if collection is Collection.LIVE_POINTS and not _match_in_play(session, now):
            return False
        fetched_at = session.scalar(
            select(CollectorSnapshot.fetched_at).where(
                CollectorSnapshot.name == collection
            )
        )
    return fetched_at is None or is_stale(fetched_at, now, (), ttl, ttl)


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
    for collection, collector, ttl in _COLLECTORS:
        if await run_in_threadpool(_is_due, session_factory, collection, now, ttl):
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
                    name=collection, expires_at=now + ttl, detail=None
                )
                await run_in_threadpool(_record, session_factory, success)
