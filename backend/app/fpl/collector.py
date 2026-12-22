from datetime import datetime
from typing import Protocol

from sqlalchemy.orm import Session, sessionmaker

from app.fpl.client import FplClient


class SignalCollector(Protocol):
    async def collect(self, now: datetime) -> None:
        """Fetch a signal and store it as collected at `now`."""


class BootstrapStaticCollector:
    """Collects FPL's gameweeks, clubs and players from `bootstrap-static/`."""

    def __init__(
        self, fpl: FplClient, session_factory: sessionmaker[Session]
    ) -> None: ...

    async def collect(self, now: datetime) -> None:
        pass
