import asyncio
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Annotated, NamedTuple

import structlog
from fastapi import Depends
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.auth.keep_alive import RefreshLockDep
from app.auth.vault import Vault, VaultDep
from app.db import SessionFactoryDep
from app.domain.rules.season_2026_27 import (
    GameweekStatus,
    finalization_time,
    gameweek_status,
)
from app.fpl.client import FplClient, FplClientDep, OneSyncFplClient
from app.fpl.collector import (
    BootstrapStaticCollector,
    EntryLeaguesCollector,
    FixturesCollector,
    LeagueStandingsCollector,
    LivePointsCollector,
    MyTeamCollector,
    RivalChipsCollector,
    SetPieceNotesCollector,
    SignalCollector,
    has_my_team_gameweek,
)
from app.fpl.freshness import (
    ENTRY_DEADLINE_TTL,
    ENTRY_TTL,
    GAMEWEEKS_DEADLINE_TTL,
    GAMEWEEKS_TTL,
    LIVE_POINTS_IDLE_TTL,
    LIVE_POINTS_TTL,
    SET_PIECE_NOTES_TTL,
    UPDATING_PAUSE,
    ClockDep,
    Collection,
    is_stale,
    stored_current_and_next,
    ttl_at,
)
from app.fpl.models import Fixture, Gameweek
from app.http_client import FplGameUpdating
from app.leagues.selection import SELECTED_LEAGUE_COLLECTIONS, current_selection
from app.sync.models import CollectorSnapshot, CollectorStatus

logger = structlog.get_logger(__name__)

_NO_PAUSE = datetime.min.replace(tzinfo=UTC)


class SyncGuard(asyncio.Lock):
    """Held by the sync of one application that is running: no other runs meanwhile.

    It also keeps what one sync leaves for the ones after it.
    """

    # Until when no sync asks FPL for anything.
    paused_until: datetime = _NO_PAUSE
    # Whether a sync of everything was skipped: the next sync to run is then one.
    everything_skipped: bool = False


SyncGuardDep = Annotated[SyncGuard, Depends(scope="lifespan")]


@dataclass(frozen=True)
class SyncContext:
    """What every sync of one application works with."""

    fpl: FplClientDep
    session_factory: SessionFactoryDep
    clock: ClockDep
    guard: SyncGuardDep
    vault: VaultDep
    refresh_lock: RefreshLockDep


SyncContextDep = Annotated[SyncContext, Depends(scope="lifespan")]


type _Build = Callable[[SyncContext], SignalCollector]


def _without_sign_in(
    collector: Callable[[FplClient, sessionmaker[Session]], SignalCollector],
) -> _Build:
    return lambda context: collector(context.fpl, context.session_factory)


def _my_team_collector(context: SyncContext) -> SignalCollector:
    return MyTeamCollector(
        context.fpl, context.session_factory, context.vault, context.refresh_lock
    )


type _HasGameweek = Callable[[Session, datetime, Vault], bool]


def _needs_no_gameweek(session: Session, now: datetime, vault: Vault) -> bool:
    return True


def _has_current_gameweek(session: Session, now: datetime, vault: Vault) -> bool:
    return "current" in stored_current_and_next(session, now)


class _Source(NamedTuple):
    """How a collection is collected, and when it applies."""

    build: _Build
    ttl: timedelta
    # Shorter before a deadline. `None` keeps `ttl` then.
    deadline_ttl: timedelta | None = None
    # Whether it applies only while an entry is connected. One of the selected league
    # applies only while a league is selected too.
    of_the_entry: bool = False
    # Whether the gameweek it is read by is stored: it applies only then.
    has_gameweek: _HasGameweek = _needs_no_gameweek


def _of_the_entry(
    build: _Build, has_gameweek: _HasGameweek = _needs_no_gameweek
) -> _Source:
    """A collection of the connected entry: all of them have the same age limits."""
    return _Source(
        build,
        ENTRY_TTL,
        ENTRY_DEADLINE_TTL,
        of_the_entry=True,
        has_gameweek=has_gameweek,
    )


# In this order: fixtures refer to the gameweeks and clubs, set-piece notes to the
# clubs, and live points to the gameweeks and players. The fixtures also say whether
# a match is in play. The team is read by the gameweeks, the standings are of a
# league the leagues list, and the chips are of the rivals in the standings.
_SOURCES = {
    Collection.BOOTSTRAP_STATIC: _Source(
        _without_sign_in(BootstrapStaticCollector),
        GAMEWEEKS_TTL,
        GAMEWEEKS_DEADLINE_TTL,
    ),
    Collection.FIXTURES: _Source(
        _without_sign_in(FixturesCollector), GAMEWEEKS_TTL, GAMEWEEKS_DEADLINE_TTL
    ),
    Collection.SET_PIECE_NOTES: _Source(
        _without_sign_in(SetPieceNotesCollector), SET_PIECE_NOTES_TTL
    ),
    Collection.LIVE_POINTS: _Source(
        _without_sign_in(LivePointsCollector),
        LIVE_POINTS_IDLE_TTL,
        has_gameweek=_has_current_gameweek,
    ),
    Collection.ENTRY_LEAGUES: _of_the_entry(_without_sign_in(EntryLeaguesCollector)),
    Collection.MY_TEAM: _of_the_entry(_my_team_collector, has_my_team_gameweek),
    Collection.LEAGUE_STANDINGS: _of_the_entry(
        _without_sign_in(LeagueStandingsCollector)
    ),
    Collection.RIVAL_CHIPS: _of_the_entry(_without_sign_in(RivalChipsCollector)),
}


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
        or is_stale(snapshot.fetched_at, now, ttl)
    )


def _plan_live_points(
    session: Session,
    snapshot: CollectorSnapshot | None,
    now: datetime,
    idle_ttl: timedelta,
) -> tuple[bool, datetime | None]:
    """Whether the points of the current gameweek at `now` are due, and their expiry.

    That gameweek is stored. The points of a finalized gameweek never expire: they are due until a collection
    has succeeded, and then no more.
    """
    current = stored_current_and_next(session, now)["current"]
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


type _Owner = tuple[int | None, ...]


class _Plan(NamedTuple):
    """What a sync is to do about a collection that applies."""

    # Whose it is, as `_owner` gives it.
    owner: _Owner
    is_due: bool
    # When what is collected now expires, or `None` if it never does.
    expires_at: datetime | None


def _owner(session: Session, collection: Collection) -> _Owner | None:
    """The connected entry and the selected league that `collection` is of.

    `None` if it does not apply.
    """
    if not _SOURCES[collection].of_the_entry:
        return ()
    selection = current_selection(session)
    owner = (
        selection
        if collection in SELECTED_LEAGUE_COLLECTIONS
        else (selection.entry_id,)
    )
    return None if None in owner else owner


def _plan(context: SyncContext, collection: Collection, now: datetime) -> _Plan | None:
    """The plan for `collection` at `now`, or `None` if it does not apply."""
    source = _SOURCES[collection]
    ttl = source.ttl
    with context.session_factory.begin() as session:
        owner = _owner(session, collection)
        if owner is None or not source.has_gameweek(session, now, context.vault):
            return None
        snapshot = session.get(CollectorSnapshot, collection)
        if collection is Collection.LIVE_POINTS:
            return _Plan(owner, *_plan_live_points(session, snapshot, now, ttl))
        deadlines = session.scalars(select(Gameweek.deadline_time))
        ttl = ttl_at(now, deadlines, ttl, source.deadline_ttl or ttl)
    return _Plan(owner, _is_due(snapshot, now, ttl), now + ttl)


def _record(
    session_factory: sessionmaker[Session],
    changes: CollectorSnapshot,
    owner: _Owner,
) -> None:
    """Write what `changes` sets to its collection's row, and leave the rest of it.

    Nothing is written if the collection is no longer of `owner`.
    """
    with session_factory.begin() as session:
        if _owner(session, Collection(changes.name)) == owner:
            session.merge(changes)


def _paused(collection: Collection) -> CollectorSnapshot:
    return CollectorSnapshot(
        name=collection,
        status=CollectorStatus.PAUSED,
        detail="Syncing is paused while FPL updates the game.",
    )


async def collect_due(context: SyncContext, *, everything: bool = False) -> None:
    """Collect whichever of FPL's data is due, or `everything` whatever its age.

    For a scheduled sync: skipped while another sync runs.
    """
    guard = context.guard
    if guard.locked():
        guard.everything_skipped |= everything
        return
    await _sync(context, everything)


async def collect_everything(context: SyncContext) -> None:
    """Collect all of FPL's data whatever its age, after any sync that is running."""
    await _sync(context, everything=True)


async def _sync(context: SyncContext, everything: bool) -> None:
    """One sync, run while holding the guard.

    It collects everything if asked to, or if a sync of everything was skipped.
    """
    guard = context.guard
    async with guard:
        everything = everything or guard.everything_skipped
        guard.everything_skipped = False
        await _collect(context, everything)


async def _collect(context: SyncContext, everything: bool) -> None:
    context = replace(context, fpl=OneSyncFplClient(context.fpl))
    now = context.clock()
    for collection in _SOURCES:
        plan = await run_in_threadpool(_plan, context, collection, now)
        if plan is None or not (plan.is_due or everything):
            continue
        not_collected = await _attempt(context, collection, now, plan.expires_at)
        if not_collected is not None:
            await run_in_threadpool(
                _record, context.session_factory, not_collected, plan.owner
            )


async def _attempt(
    context: SyncContext,
    collection: Collection,
    now: datetime,
    expires_at: datetime | None,
) -> CollectorSnapshot | None:
    """Collect `collection`, unless syncing is paused.

    The collector records its success with the data. Otherwise return what to record.
    """
    if now < context.guard.paused_until:
        return _paused(collection)
    try:
        await _SOURCES[collection].build(context).collect(now, expires_at)
    except FplGameUpdating:
        context.guard.paused_until = context.clock() + UPDATING_PAUSE
        logger.warning("sync paused: FPL is updating the game")
        return _paused(collection)
    except Exception:
        # Not raised, so that the run goes on to the next collection.
        logger.exception("collection failed", collection=collection.value)
        return CollectorSnapshot(
            name=collection,
            status=CollectorStatus.FAILED,
            # Shown to the user, so without what the error says: it holds URLs.
            detail="The data could not be collected from FPL.",
        )
    return None


def _locked_down_today(session_factory: sessionmaker[Session], now: datetime) -> bool:
    """Whether the current gameweek at `now` was locked down on the day of `now`."""
    with session_factory.begin() as session:
        current = stored_current_and_next(session, now).get("current")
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


async def collect_after_lockdown(context: SyncContext) -> None:
    """Collect everything on the morning the current gameweek is locked down."""
    if await run_in_threadpool(
        _locked_down_today, context.session_factory, context.clock()
    ):
        await collect_due(context, everything=True)
