"""The one shape of the answers with FPL's data."""

from datetime import datetime, timedelta
from typing import Literal

from pydantic import AwareDatetime, BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.fpl.freshness import is_stale
from app.sync.models import CollectorSnapshot, CollectorStatus

CollectionState = Literal["not_synced", "not_collected", "ok"]


class CollectedOut[Item](BaseModel):
    state: CollectionState
    items: list[Item]
    fetched_at: AwareDatetime | None
    stale: bool
    note: str | None


def _collection_state(session: Session, fetched_at: datetime | None) -> CollectionState:
    """The state of a collection last fetched at `fetched_at`."""
    if fetched_at is not None:
        return "ok"
    last_fetched = session.scalar(select(func.max(CollectorSnapshot.fetched_at)))
    return "not_collected" if last_fetched else "not_synced"


def _refresh_note(snapshot: CollectorSnapshot | None) -> str | None:
    """The note on a collection whose `collector_snapshot` row is `snapshot`."""
    if snapshot and snapshot.status in (CollectorStatus.FAILED, CollectorStatus.PAUSED):
        return "The last refresh from FPL failed."


def collected_out[Item](
    session: Session,
    snapshot: CollectorSnapshot | None,
    items: list[Item],
    now: datetime,
    ttl: timedelta,
) -> CollectedOut[Item]:
    """The answer with the `items` of the collection whose row is `snapshot`.

    They are stale once they have outlived `ttl`.
    """
    fetched_at = snapshot.fetched_at if snapshot else None
    return CollectedOut(
        state=_collection_state(session, fetched_at),
        items=items,
        fetched_at=fetched_at,
        stale=fetched_at is not None and is_stale(fetched_at, now, ttl),
        note=_refresh_note(snapshot),
    )
