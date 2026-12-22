from datetime import datetime
from enum import StrEnum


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


def current_time() -> datetime: ...
