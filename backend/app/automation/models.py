from enum import StrEnum

from sqlalchemy import CheckConstraint, ForeignKey, false, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, enum_type


class RuleAction(StrEnum):
    SYNC = "sync"
    SOLVE = "solve"
    APPLY = "apply"
    NOTIFY = "notify"


class AutoApplyMode(StrEnum):
    DRY_RUN_ONLY = "dry_run_only"
    ARMED = "armed"


class ScheduledRule(Base):
    __tablename__ = "scheduled_rule"
    __table_args__ = (CheckConstraint("offset_minutes > 0", name="offset"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    offset_minutes: Mapped[int]
    action: Mapped[RuleAction] = mapped_column(enum_type(RuleAction, "action"))
    enabled: Mapped[bool]


class AutoApplyPolicy(Base):
    __tablename__ = "auto_apply_policy"
    __table_args__ = (
        CheckConstraint("id = 1", name="singleton"),
        CheckConstraint(
            "window_end_minutes >= 2 AND window_start_minutes <= 120"
            " AND window_end_minutes < window_start_minutes",
            name="window",
        ),
        CheckConstraint("max_hits BETWEEN 0 AND 3", name="max_hits"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    mode: Mapped[AutoApplyMode] = mapped_column(
        enum_type(AutoApplyMode, "mode"),
        default=AutoApplyMode.DRY_RUN_ONLY,
        server_default=AutoApplyMode.DRY_RUN_ONLY.value,
    )
    window_start_minutes: Mapped[int] = mapped_column(
        default=120, server_default=text("120")
    )
    window_end_minutes: Mapped[int] = mapped_column(default=2, server_default=text("2"))
    max_hits: Mapped[int] = mapped_column(default=0, server_default=text("0"))
    min_gain: Mapped[float] = mapped_column(default=0.0, server_default=text("0"))
    armed_chip_gameweek_id: Mapped[int | None] = mapped_column(
        ForeignKey("gameweek.id")
    )
    kill_switch: Mapped[bool] = mapped_column(default=False, server_default=false())
