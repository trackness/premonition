from datetime import datetime
from enum import StrEnum

from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, enum_type


class CollectorStatus(StrEnum):
    OK = "ok"
    STALE = "stale"
    FAILED = "failed"
    PAUSED = "paused"


class CollectorSnapshot(Base):
    __tablename__ = "collector_snapshot"

    name: Mapped[str] = mapped_column(primary_key=True)
    fetched_at: Mapped[datetime | None]
    expires_at: Mapped[datetime | None]
    status: Mapped[CollectorStatus] = mapped_column(
        enum_type(CollectorStatus, "status")
    )
    detail: Mapped[str | None]
