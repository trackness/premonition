from datetime import datetime

from sqlalchemy.orm import Session, sessionmaker

from app.fpl.client import FplClient


class EntryLeaguesCollector:
    """Collects the private Classic leagues of the connected entry."""

    def __init__(self, fpl: FplClient, session_factory: sessionmaker[Session]) -> None:
        pass

    async def collect(self, now: datetime) -> None:
        pass
