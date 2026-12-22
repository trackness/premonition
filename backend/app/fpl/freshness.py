from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from enum import StrEnum

# How close to a deadline, before or after it, the shorter TTL applies.
DEADLINE_WINDOW = timedelta(hours=3)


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


def is_stale(
    fetched_at: datetime,
    now: datetime,
    deadlines: Iterable[datetime],
    ttl: timedelta,
    deadline_ttl: timedelta,
) -> bool:
    """Whether data fetched at `fetched_at` has outlived its TTL at `now`.

    The TTL is `deadline_ttl` while one of `deadlines` is within `DEADLINE_WINDOW`
    of `now`, before or after it, and `ttl` otherwise.
    """
    if any(abs(deadline - now) <= DEADLINE_WINDOW for deadline in deadlines):
        ttl = deadline_ttl
    return now - fetched_at > ttl
