from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Annotated, Literal, Protocol

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.fpl.models import Gameweek
from app.sync.models import CollectorSnapshot, CollectorStatus

# How long before a deadline, and until it, the shorter TTL applies.
DEADLINE_WINDOW = timedelta(hours=2)

GAMEWEEKS_TTL = timedelta(minutes=30)
GAMEWEEKS_DEADLINE_TTL = timedelta(minutes=5)
# Of all that is collected for the connected entry.
ENTRY_TTL = timedelta(hours=1)
ENTRY_DEADLINE_TTL = timedelta(minutes=5)
SET_PIECE_NOTES_TTL = timedelta(hours=24)
# While a match is in play, and otherwise until the gameweek is finalized.
LIVE_POINTS_TTL = timedelta(minutes=2)
LIVE_POINTS_IDLE_TTL = timedelta(minutes=30)
# How long no sync asks FPL for anything after it says it is updating the game.
UPDATING_PAUSE = timedelta(minutes=5)


class Collection(StrEnum):
    """The `collector_snapshot` row of each collection."""

    BOOTSTRAP_STATIC = "bootstrap-static"
    FIXTURES = "fixtures"
    LIVE_POINTS = "live-points"
    SET_PIECE_NOTES = "set-piece-notes"
    ENTRY_LEAGUES = "entry-leagues"
    MY_TEAM = "my-team"
    LEAGUE_STANDINGS = "league-standings"
    RIVAL_CHIPS = "rival-chips"


def current_time() -> datetime:
    return datetime.now(UTC)


NowDep = Annotated[datetime, Depends(current_time)]


def get_clock() -> Callable[[], datetime]:
    """What tells the time to whatever outlasts a request, such as a job or a sync.

    It returns a function that gives the present time at each call.
    """
    return current_time


ClockDep = Annotated[Callable[[], datetime], Depends(get_clock, scope="lifespan")]


class HasDeadline(Protocol):
    deadline_time: datetime


CurrentOrNext = Literal["current", "next"]


def current_and_next[Item: HasDeadline](
    gameweeks: Sequence[Item], now: datetime
) -> list[tuple[CurrentOrNext, Item]]:
    """The current and the next of `gameweeks` at `now`, chosen by their deadlines.

    The current one is the last whose deadline has come, and the next one the first
    whose deadline has not. Either is left out if there is none.
    """
    ordered = sorted(gameweeks, key=lambda g: g.deadline_time)
    passed = [g for g in ordered if g.deadline_time <= now]
    upcoming = [g for g in ordered if g.deadline_time > now]
    return [("current", g) for g in passed[-1:]] + [("next", g) for g in upcoming[:1]]


def stored_current_and_next(
    session: Session, now: datetime
) -> dict[CurrentOrNext, Gameweek]:
    """The current and the next of the stored gameweeks at `now`."""
    gameweeks = session.scalars(select(Gameweek)).all()
    return dict(current_and_next(gameweeks, now))


def ttl_at(
    now: datetime,
    deadlines: Iterable[datetime],
    ttl: timedelta,
    deadline_ttl: timedelta,
) -> timedelta:
    """The TTL that holds at `now`.

    It is `deadline_ttl` from `DEADLINE_WINDOW` before one of `deadlines` until it,
    and `ttl` otherwise.
    """
    if any(now <= deadline <= now + DEADLINE_WINDOW for deadline in deadlines):
        return deadline_ttl
    return ttl


def is_stale(fetched_at: datetime, now: datetime, ttl: timedelta) -> bool:
    """Whether data fetched at `fetched_at` has outlived `ttl` at `now`."""
    return now - fetched_at > ttl


def mark_collected(
    session: Session,
    collection: Collection,
    now: datetime,
    expires_at: datetime | None,
) -> None:
    """Mark `collection` as collected at `now`, in the transaction of `session`.

    The data expires at `expires_at`, or never if that is `None`. It belongs in the
    transaction that stores the data: a row written apart could be left without its
    expiry.
    """
    session.merge(
        CollectorSnapshot(
            name=collection,
            fetched_at=now,
            expires_at=expires_at,
            status=CollectorStatus.OK,
            detail=None,
        )
    )
