from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import JSON, ForeignKey, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, enum_type


class LeagueType(StrEnum):
    CLASSIC = "classic"
    H2H = "h2h"


class League(Base):
    __tablename__ = "league"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    name: Mapped[str]
    league_type: Mapped[LeagueType] = mapped_column(
        enum_type(LeagueType, "league_type")
    )
    selected: Mapped[bool]
    member_count: Mapped[int | None]
    # The rank of the user's entry.
    entry_rank: Mapped[int | None]


class Rival(Base):
    __tablename__ = "rival"
    __table_args__ = (UniqueConstraint("league_id", "entry_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    league_id: Mapped[int] = mapped_column(
        ForeignKey("league.id", ondelete="CASCADE"), index=True
    )
    entry_id: Mapped[int]
    player_name: Mapped[str]
    entry_name: Mapped[str]
    rank: Mapped[int]
    total: Mapped[int]
    event_total: Mapped[int]
    pinned: Mapped[bool]
    chips_used: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    fetched_at: Mapped[datetime]
