import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated, NamedTuple

import structlog
from fastapi import Depends
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.auth.vault import Vault
from app.domain.rules.season_2026_27 import (
    GameweekStatus,
    finalization_time,
    gameweek_status,
)
from app.fpl.client import FplClient
from app.fpl.collector import (
    BootstrapStaticCollector,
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
    GAMEWEEKS_DEADLINE_TTL,
    GAMEWEEKS_TTL,
    LEAGUES_DEADLINE_TTL,
    LEAGUES_TTL,
    LIVE_POINTS_IDLE_TTL,
    LIVE_POINTS_TTL,
    SET_PIECE_NOTES_TTL,
    UPDATING_PAUSE,
    Collection,
    is_stale,
    stored_current_and_next,
    ttl_at,
)
from app.fpl.leagues import (
    SELECTED_LEAGUE_COLLECTIONS,
    EntryLeaguesCollector,
    current_selection,
)
from app.fpl.models import Fixture, Gameweek
from app.http_client import FplGameUpdating
from app.sync.models import CollectorSnapshot, CollectorStatus

logger = structlog.get_logger(__name__)

type _Build = Callable[
    [FplClient, sessionmaker[Session], Vault, asyncio.Lock], SignalCollector
]


def _without_sign_in(
    collector: Callable[[FplClient, sessionmaker[Session]], SignalCollector],
) -> _Build:
    """`collector`, built as one that uses the sign-in is."""
    return lambda fpl, session_factory, vault, lock: collector(fpl, session_factory)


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
        LEAGUES_TTL,
        LEAGUES_DEADLINE_TTL,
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
    Collection.MY_TEAM: _of_the_entry(MyTeamCollector, has_my_team_gameweek),
    Collection.LEAGUE_STANDINGS: _of_the_entry(
        _without_sign_in(LeagueStandingsCollector)
    ),
    Collection.RIVAL_CHIPS: _of_the_entry(_without_sign_in(RivalChipsCollector)),
}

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
    """As `_plan`, for the points of the current gameweek at `now`, which is stored.

    The points of a finalized gameweek never expire: they are due until a collection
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


def _owner(session: Session, collection: Collection) -> tuple[int | None, ...] | None:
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


def _plan(
    session_factory: sessionmaker[Session],
    collection: Collection,
    now: datetime,
    vault: Vault,
) -> tuple[tuple[int | None, ...], bool, datetime | None] | None:
    """Whose `collection` is, whether it is due at `now`, and when it then expires.

    `None` if it does not apply.
    """
    source = _SOURCES[collection]
    ttl = source.ttl
    with session_factory.begin() as session:
        owner = _owner(session, collection)
        if owner is None or not source.has_gameweek(session, now, vault):
            return None
        snapshot = session.get(CollectorSnapshot, collection)
        if collection is Collection.LIVE_POINTS:
            return owner, *_plan_live_points(session, snapshot, now, ttl)
        deadlines = session.scalars(select(Gameweek.deadline_time))
        ttl = ttl_at(now, deadlines, ttl, source.deadline_ttl or ttl)
    return owner, _is_due(snapshot, now, ttl), now + ttl


def _record(
    session_factory: sessionmaker[Session],
    changes: CollectorSnapshot,
    owner: tuple[int | None, ...],
) -> None:
    """Write what `changes` sets to its collection's row, and leave the rest of it.

    Nothing is written if the collection is no longer of `owner`.
    """
    with session_factory.begin() as session:
        if _owner(session, Collection(changes.name)) == owner:
            session.merge(changes)


def _record_paused(
    session_factory: sessionmaker[Session],
    collection: Collection,
    owner: tuple[int | None, ...],
) -> None:
    paused = CollectorSnapshot(
        name=collection,
        status=CollectorStatus.PAUSED,
        detail="Syncing is paused while FPL updates the game.",
    )
    _record(session_factory, paused, owner)


async def collect_due(
    fpl: FplClient,
    session_factory: sessionmaker[Session],
    clock: Callable[[], datetime],
    guard: SyncGuard,
    vault: Vault,
    lock: asyncio.Lock,
    *,
    everything: bool = False,
) -> None:
    """Collect whichever of FPL's data is due, or `everything` whatever its age.

    For a scheduled sync: skipped while another sync runs.
    """
    if guard.locked():
        guard.everything_skipped |= everything
        return
    await _sync(fpl, session_factory, clock, guard, vault, lock, everything)


async def collect_everything(
    fpl: FplClient,
    session_factory: sessionmaker[Session],
    clock: Callable[[], datetime],
    guard: SyncGuard,
    vault: Vault,
    lock: asyncio.Lock,
) -> None:
    """Collect all of FPL's data whatever its age, after any sync that is running."""
    await _sync(fpl, session_factory, clock, guard, vault, lock, everything=True)


async def _sync(
    fpl: FplClient,
    session_factory: sessionmaker[Session],
    clock: Callable[[], datetime],
    guard: SyncGuard,
    vault: Vault,
    lock: asyncio.Lock,
    everything: bool,
) -> None:
    """One sync, run while holding `guard`.

    It collects everything if asked to, or if a sync of everything was skipped.
    """
    async with guard:
        everything = everything or guard.everything_skipped
        guard.everything_skipped = False
        await _collect(fpl, session_factory, clock, guard, vault, lock, everything)


async def _collect(
    fpl: FplClient,
    session_factory: sessionmaker[Session],
    clock: Callable[[], datetime],
    guard: SyncGuard,
    vault: Vault,
    lock: asyncio.Lock,
    everything: bool,
) -> None:
    now = clock()
    for collection, source in _SOURCES.items():
        plan = await run_in_threadpool(_plan, session_factory, collection, now, vault)
        if plan is None:
            continue
        owner, due, expires_at = plan
        if due or everything:
            if now < guard.paused_until:
                await run_in_threadpool(
                    _record_paused, session_factory, collection, owner
                )
                continue
            try:
                collector = source.build(fpl, session_factory, vault, lock)
                await collector.collect(now, expires_at)
            except FplGameUpdating:
                guard.paused_until = clock() + UPDATING_PAUSE
                logger.warning("sync paused: FPL is updating the game")
                await run_in_threadpool(
                    _record_paused, session_factory, collection, owner
                )
            except Exception:
                # Not raised, so that the run goes on to the next collection.
                logger.exception("collection failed", collection=collection.value)
                failure = CollectorSnapshot(
                    name=collection,
                    status=CollectorStatus.FAILED,
                    # Shown to the user, so without what the error says: it holds URLs.
                    detail="The data could not be collected from FPL.",
                )
                await run_in_threadpool(_record, session_factory, failure, owner)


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


async def collect_after_lockdown(
    fpl: FplClient,
    session_factory: sessionmaker[Session],
    clock: Callable[[], datetime],
    guard: SyncGuard,
    vault: Vault,
    lock: asyncio.Lock,
) -> None:
    """Collect everything on the morning the current gameweek is locked down."""
    if await run_in_threadpool(_locked_down_today, session_factory, clock()):
        await collect_due(
            fpl, session_factory, clock, guard, vault, lock, everything=True
        )
