from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import JSON, CheckConstraint, ForeignKey, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, enum_type


class ProjectionSource(StrEnum):
    INTERNAL = "internal"
    SOLIO = "solio"
    BLEND = "blend"


class LeakKind(StrEnum):
    STARTS = "starts"
    CAMEO = "cameo"
    OUT = "out"


class LeakSource(StrEnum):
    QUICK_BAR = "quick_bar"
    WEBHOOK = "webhook"
    NEWS = "news"


class PlayerProjection(Base):
    __tablename__ = "player_projection"
    __table_args__ = (UniqueConstraint("player_id", "gameweek_id", "source"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    player_id: Mapped[int] = mapped_column(ForeignKey("player.id"))
    gameweek_id: Mapped[int] = mapped_column(ForeignKey("gameweek.id"))
    source: Mapped[ProjectionSource] = mapped_column(
        enum_type(ProjectionSource, "source")
    )
    p_zero: Mapped[float]
    p_one_to_59: Mapped[float]
    p_sixty_plus: Mapped[float]
    expected_minutes: Mapped[float]
    expected_points: Mapped[float]
    components: Mapped[dict[str, Any]] = mapped_column(JSON)
    computed_at: Mapped[datetime]


class LeakOverride(Base):
    __tablename__ = "leak_override"
    __table_args__ = (CheckConstraint("minutes IN (85, 12, 0)", name="minutes"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    player_id: Mapped[int] = mapped_column(ForeignKey("player.id"))
    gameweek_id: Mapped[int] = mapped_column(ForeignKey("gameweek.id"))
    kind: Mapped[LeakKind] = mapped_column(enum_type(LeakKind, "kind"))
    minutes: Mapped[int]
    source: Mapped[LeakSource] = mapped_column(enum_type(LeakSource, "source"))
    created_at: Mapped[datetime]
