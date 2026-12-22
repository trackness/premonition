import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated

import structlog
from fastapi import Depends
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import event, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.domain.rules.season_2026_27 import (
    GameweekStatus,
    finalization_time,
    gameweek_status,
)
from app.fpl.client import FplClient
from app.fpl.collector import (
    BootstrapStaticCollector,
    FixturesCollector,
    LivePointsCollector,
    SetPieceNotesCollector,
)
from app.fpl.freshness import (
    GAMEWEEKS_DEADLINE_TTL,
    GAMEWEEKS_TTL,
    LIVE_POINTS_IDLE_TTL,
    LIVE_POINTS_TTL,
    SET_PIECE_NOTES_TTL,
    UPDATING_PAUSE,
    Collection,
    current_and_next,
    is_stale,
    ttl_at,
)
from app.fpl.models import Fixture, Gameweek
from app.http_client import FplGameUpdating
from app.sync.models import CollectorSnapshot, CollectorStatus

logger = structlog.get_logger(__name__)

# Each with its TTL. In this order: fixtures refer to the gameweeks and clubs,
# set-piece notes to the clubs, and live points to the gameweeks and players. The
# fixtures also say whether a match is in play.
_COLLECTORS = (
    (Collection.BOOTSTRAP_STATIC, BootstrapStaticCollector, GAMEWEEKS_TTL),
    (Collection.FIXTURES, FixturesCollector, GAMEWEEKS_TTL),
    (Collection.SET_PIECE_NOTES, SetPieceNotesCollector, SET_PIECE_NOTES_TTL),
    (Collection.LIVE_POINTS, LivePointsCollector, LIVE_POINTS_IDLE_TTL),
)

# Shorter before a deadline. A collection not named here keeps its TTL then.
_DEADLINE_TTLS = {
    Collection.BOOTSTRAP_STATIC: GAMEWEEKS_DEADLINE_TTL,
    Collection.FIXTURES: GAMEWEEKS_DEADLINE_TTL,
}


_NO_PAUSE = datetime.min.replace(tzinfo=UTC)


class SyncPause:
    """The pause that all syncs of one application observe, kept between their runs."""

    # Until when no sync asks FPL for anything.
    until: datetime = _NO_PAUSE


SyncPauseDep = Annotated[SyncPause, Depends(scope="lifespan")]


class SyncGuard(asyncio.Lock):
    """Held by the sync of one application that is running: no other runs meanwhile."""

    # Whether a sync of everything was skipped: the next sync to run is then one.
    everything_skipped: bool = False


SyncGuardDep = Annotated[SyncGuard, Depends(scope="lifespan")]


def _current_gameweek(session: Session, now: datetime) -> Gameweek | None:
    """The current one of the stored gameweeks at `now`."""
    gameweeks = session.scalars(select(Gameweek)).all()
    return dict(current_and_next(gameweeks, now)).get("current")


def _match_in_play(session: Session, gameweek_id: int, now: datetime) -> bool:
    in_play = select(Fixture.id).where(
        Fixture.gameweek_id == gameweek_id,
        Fixture.kickoff_time <= now,
        Fixture.finished_provisional.is_(False),
    )
    return session.scalar(in_play) is not None


def _is_due(snapshot: CollectorSnapshot | None, now: datetime, ttl: timedelta) -> bool:
    """Whether the data of `snapshot` is to be collected at `now`.

    It is if it was never fetched, has outlived `ttl`, or the last sync of it failed or
    was held back by a pause.
    """
    return (
        snapshot is None
        or snapshot.fetched_at is None
        or snapshot.status is not CollectorStatus.OK
        or is_stale(snapshot.fetched_at, now, (), ttl, ttl)
    )


def _plan_live_points(
    session: Session,
    snapshot: CollectorSnapshot | None,
    now: datetime,
    idle_ttl: timedelta,
) -> tuple[bool, datetime | None]:
    """As `_plan`, for the points of the current gameweek at `now`.

    The points of a finalized gameweek never expire: they are due until a collection
    has succeeded, and then no more.
    """
    current = _current_gameweek(session, now)
    if current is None:
        return False, None
    if snapshot and snapshot.fetched_at and snapshot.fetched_at < current.deadline_time:
        snapshot = None  # The row holds an earlier gameweek's points.
    if gameweek_status(current.data_checked) is GameweekStatus.FINALIZED:
        is_final = (
            snapshot is not None
            and snapshot.status is CollectorStatus.OK
            and snapshot.expires_at is None
        )
        return not is_final, None
    ttl = LIVE_POINTS_TTL if _match_in_play(session, current.id, now) else idle_ttl
    return _is_due(snapshot, now, ttl), now + ttl


def _plan(
    session_factory: sessionmaker[Session],
    collection: Collection,
    now: datetime,
    ttl: timedelta,
) -> tuple[bool, datetime | None]:
    """Whether `collection` is due at `now`, and when what is then collected expires."""
    with session_factory.begin() as session:
        snapshot = session.get(CollectorSnapshot, collection)
        if collection is Collection.LIVE_POINTS:
            return _plan_live_points(session, snapshot, now, ttl)
        deadlines = session.scalars(select(Gameweek.deadline_time))
        ttl = ttl_at(now, deadlines, ttl, _DEADLINE_TTLS.get(collection, ttl))
    return _is_due(snapshot, now, ttl), now + ttl


def _record(session_factory: sessionmaker[Session], changes: CollectorSnapshot) -> None:
    """Write what `changes` sets to its collection's row, and leave the rest of it."""
    with session_factory.begin() as session:
        session.merge(changes)


class _CompletingSession(Session):
    """Completes a collector's row as it is written, with `info["expires_at"]`."""


@event.listens_for(_CompletingSession, "before_flush")
def _complete(session: Session, *_: object) -> None:
    for row in [*session.new, *session.dirty]:
        if isinstance(row, CollectorSnapshot):
            row.expires_at = session.info["expires_at"]
            row.detail = None


def _completing(
    session_factory: sessionmaker[Session], expires_at: datetime | None
) -> sessionmaker[Session]:
    """A copy of `session_factory` that completes a collector's row as it is written.

    In the collector's own transaction, so a run cut short leaves no half-written row:
    one without its expiry would stand for final points.
    """
    return sessionmaker(
        **session_factory.kw,
        class_=_CompletingSession,
        info={"expires_at": expires_at},
    )


def _record_paused(
    session_factory: sessionmaker[Session], collection: Collection
) -> None:
    paused = CollectorSnapshot(
        name=collection,
        status=CollectorStatus.PAUSED,
        detail="Syncing is paused while FPL updates the game.",
    )
    _record(session_factory, paused)


async def collect_due(
    fpl: FplClient,
    session_factory: sessionmaker[Session],
    clock: Callable[[], datetime],
    pause: SyncPause,
    guard: SyncGuard,
    *,
    everything: bool = False,
) -> None:
    """Collect whichever of FPL's public data is due, or `everything` whatever its age.

    Skipped while another sync runs.
    """
    if guard.locked():
        guard.everything_skipped |= everything
        return
    async with guard:
        everything = everything or guard.everything_skipped
        guard.everything_skipped = False
        await _collect(fpl, session_factory, clock, pause, everything)


async def _collect(
    fpl: FplClient,
    session_factory: sessionmaker[Session],
    clock: Callable[[], datetime],
    pause: SyncPause,
    everything: bool,
) -> None:
    now = clock()
    for collection, collector, ttl in _COLLECTORS:
        due, expires_at = await run_in_threadpool(
            _plan, session_factory, collection, now, ttl
        )
        if due or everything:
            if now < pause.until:
                await run_in_threadpool(_record_paused, session_factory, collection)
                continue
            try:
                factory = _completing(session_factory, expires_at)
                await collector(fpl, factory).collect(now)
            except FplGameUpdating:
                pause.until = clock() + UPDATING_PAUSE
                logger.warning("sync paused: FPL is updating the game")
                await run_in_threadpool(_record_paused, session_factory, collection)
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


def _locked_down_today(session_factory: sessionmaker[Session], now: datetime) -> bool:
    """Whether the current gameweek at `now` was locked down on the day of `now`."""
    with session_factory.begin() as session:
        current = _current_gameweek(session, now)
        if current is None:
            return False
        # A match without a kickoff time says nothing about when the last one is.
        last_kickoff = session.scalar(
            select(func.max(Fixture.kickoff_time)).where(
                Fixture.gameweek_id == current.id
            )
        )
    # A match ends on the day of its kickoff, so either gives the same lockdown.
    return (
        last_kickoff is not None
        and finalization_time(last_kickoff).date() == now.date()
    )


async def collect_after_lockdown(
    fpl: FplClient,
    session_factory: sessionmaker[Session],
    clock: Callable[[], datetime],
    pause: SyncPause,
    guard: SyncGuard,
) -> None:
    """Collect everything on the morning the current gameweek is locked down."""
    if await run_in_threadpool(_locked_down_today, session_factory, clock()):
        await collect_due(fpl, session_factory, clock, pause, guard, everything=True)
