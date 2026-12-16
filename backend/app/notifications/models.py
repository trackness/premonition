from datetime import datetime
from enum import StrEnum

from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, enum_type


class SinkKind(StrEnum):
    NTFYS = "ntfys"
    GOTIFYS = "gotifys"


class Severity(StrEnum):
    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


class NotificationSink(Base):
    __tablename__ = "notification_sink"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[SinkKind] = mapped_column(enum_type(SinkKind, "kind"))
    host: Mapped[str]
    topic: Mapped[str]
    # A Fernet token.
    secret: Mapped[bytes | None]
    min_severity: Mapped[Severity] = mapped_column(enum_type(Severity, "min_severity"))
    enabled: Mapped[bool]


class NotificationDelivery(Base):
    __tablename__ = "notification_delivery"

    id: Mapped[int] = mapped_column(primary_key=True)
    sink_id: Mapped[int] = mapped_column(
        ForeignKey("notification_sink.id", ondelete="CASCADE"), index=True
    )
    severity: Mapped[Severity] = mapped_column(enum_type(Severity, "severity"))
    title: Mapped[str]
    sent_at: Mapped[datetime]
    success: Mapped[bool]
    error: Mapped[str | None]
