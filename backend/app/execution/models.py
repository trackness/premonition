from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import JSON, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, enum_type


class ExecutionOutcome(StrEnum):
    DRY_RUN = "dry_run"
    APPLIED = "applied"
    ABORTED = "aborted"
    FAILED = "failed"


class ExecutionAudit(Base):
    __tablename__ = "execution_audit"

    id: Mapped[int] = mapped_column(primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(unique=True)
    gameweek_id: Mapped[int] = mapped_column(ForeignKey("gameweek.id"))
    remote_user: Mapped[str | None]
    dry_run: Mapped[bool]
    transfers_payload: Mapped[dict[str, Any] | None] = mapped_column(
        JSON(none_as_null=True)
    )
    my_team_payload: Mapped[dict[str, Any] | None] = mapped_column(
        JSON(none_as_null=True)
    )
    expected_state_hash: Mapped[str] = mapped_column(String(64))
    outcome: Mapped[ExecutionOutcome] = mapped_column(
        enum_type(ExecutionOutcome, "outcome")
    )
    detail: Mapped[str | None]
    created_at: Mapped[datetime]
