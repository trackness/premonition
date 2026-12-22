import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Annotated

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
    stored_current_and_next,
)
from app.fpl.freshness import (
    GAMEWEEKS_DEADLINE_TTL,
    GAMEWEEKS_TTL,
    LEAGUES_TTL,
    LIVE_POINTS_IDLE_TTL,
    LIVE_POINTS_TTL,
    SET_PIECE_NOTES_TTL,
    UPDATING_PAUSE,
    Collection,
    is_stale,
    ttl_at,
)
from app.fpl.leagues import (
    SELECTED_LEAGUE_COLLECTIONS,
    EntryLeaguesCollector,
    connected_entry_id,
    selected_league_id,
)
from app.fpl.models import Fixture, Gameweek
from app.http_client import FplGameUpdating
from app.sync.models import CollectorSnapshot, CollectorStatus

logger = structlog.get_logger(__name__)

# Each with its TTL. In this order: fixtures refer to the gameweeks and clubs,
# set-piece notes to the clubs, and live points to the gameweeks and players. The
# fixtures also say whether a match is in play. The team is read by the gameweeks,
# the standings are of a league the leagues list, and the chips are of the rivals in
# the standings.
_COLLECTORS = (
    (Collection.BOOTSTRAP_STATIC, BootstrapStaticCollector, GAMEWEEKS_TTL),
    (Collection.FIXTURES, FixturesCollector, GAMEWEEKS_TTL),
    (Collection.SET_PIECE_NOTES, SetPieceNotesCollector, SET_PIECE_NOTES_TTL),
    (Collection.LIVE_POINTS, LivePointsCollector, LIVE_POINTS_IDLE_TTL),
    (Collection.ENTRY_LEAGUES, EntryLeaguesCollector, LEAGUES_TTL),
    (Collection.MY_TEAM, MyTeamCollector, LEAGUES_TTL),
    (Collection.LEAGUE_STANDINGS, LeagueStandingsCollector, LEAGUES_TTL),
    (Collection.RIVAL_CHIPS, RivalChipsCollector, LEAGUES_TTL),
)

# These apply only while an entry is connected, those of the selected league only
# while a league is selected too.
_OF_THE_ENTRY = {
    Collection.ENTRY_LEAGUES,
    Collection.MY_TEAM,
    *SELECTED_LEAGUE_COLLECTIONS,
}

# Shorter before a deadline. A collection not named here keeps its TTL then.
_DEADLINE_TTLS = {
    Collection.BOOTSTRAP_STATIC: GAMEWEEKS_DEADLINE_TTL,
    Collection.FIXTURES: GAMEWEEKS_DEADLINE_TTL,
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
    """As `_plan`, for the points of the current gameweek at `now`.

    The points of a finalized gameweek never expire: they are due until a collection
    has succeeded, and then no more.
    """
    current = stored_current_and_next(session, now).get("current")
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


def _owner(session: Session, collection: Collection) -> tuple[int | None, ...] | None:
    """The connected entry and the selected league that `collection` is of.

    `None` if it does not apply.
    """
    owner = []
    if collection in _OF_THE_ENTRY:
        owner.append(connected_entry_id(session))
    if collection in SELECTED_LEAGUE_COLLECTIONS:
        owner.append(selected_league_id(session))
    return None if None in owner else tuple(owner)


def _plan(
    session_factory: sessionmaker[Session],
    collection: Collection,
    now: datetime,
    ttl: timedelta,
) -> tuple[tuple[int | None, ...], bool, datetime | None] | None:
    """Whose `collection` is, whether it is due at `now`, and when it then expires.

    `None` if it does not apply.
    """
    with session_factory.begin() as session:
        owner = _owner(session, collection)
        if owner is None:
            return None
        snapshot = session.get(CollectorSnapshot, collection)
        if collection is Collection.LIVE_POINTS:
            return owner, *_plan_live_points(session, snapshot, now, ttl)
        deadlines = session.scalars(select(Gameweek.deadline_time))
        ttl = ttl_at(now, deadlines, ttl, _DEADLINE_TTLS.get(collection, ttl))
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

    Skipped while another sync runs.
    """
    if guard.locked():
        guard.everything_skipped |= everything
        return
    async with guard:
        everything = everything or guard.everything_skipped
        guard.everything_skipped = False
        my_team = partial(MyTeamCollector, vault=vault, lock=lock)
        await _collect(fpl, session_factory, clock, guard, my_team, everything)


async def _collect(
    fpl: FplClient,
    session_factory: sessionmaker[Session],
    clock: Callable[[], datetime],
    guard: SyncGuard,
    my_team: Callable[[FplClient, sessionmaker[Session]], MyTeamCollector],
    everything: bool,
) -> None:
    now = clock()
    for collection, collector, ttl in _COLLECTORS:
        plan = await run_in_threadpool(_plan, session_factory, collection, now, ttl)
        if plan is None:
            continue
        owner, due, expires_at = plan
        if due or everything:
            if now < guard.paused_until:
                await run_in_threadpool(
                    _record_paused, session_factory, collection, owner
                )
                continue
            build = my_team if collector is MyTeamCollector else collector
            try:
                await build(fpl, session_factory).collect(now, expires_at)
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
