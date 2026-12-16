from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import select

from app.db import ReadSessionDep
from app.notifications.models import NotificationSink, Severity, SinkKind

router = APIRouter(prefix="/api/notifications", tags=["notifications"])


class NotificationSinkOut(BaseModel):
    id: int
    kind: SinkKind
    host: str
    topic: str
    min_severity: Severity
    enabled: bool
    has_secret: bool


@router.get("/sinks")
def list_notification_sinks(session: ReadSessionDep) -> list[NotificationSinkOut]:
    return [
        NotificationSinkOut(
            id=sink.id,
            kind=sink.kind,
            host=sink.host,
            topic=sink.topic,
            min_severity=sink.min_severity,
            enabled=sink.enabled,
            has_secret=sink.secret is not None,
        )
        for sink in session.scalars(
            select(NotificationSink).order_by(NotificationSink.id)
        )
    ]
