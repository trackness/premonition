from app.notifications.models import NotificationSink, Severity, SinkKind


def test_sinks_are_empty_before_the_first_sink(client):
    response = client.get("/api/notifications/sinks")
    assert response.status_code == 200
    assert response.json() == []


def test_sinks_never_expose_their_secret(client, session_factory):
    with session_factory.begin() as session:
        session.add(
            NotificationSink(
                kind=SinkKind.NTFYS,
                host="ntfy.example.com",
                topic="premonition",
                secret=b"fernet-token",
                min_severity=Severity.WARNING,
                enabled=True,
            )
        )
    response = client.get("/api/notifications/sinks")
    assert response.json() == [
        {
            "id": 1,
            "kind": "ntfys",
            "host": "ntfy.example.com",
            "topic": "premonition",
            "min_severity": "WARNING",
            "enabled": True,
            "has_secret": True,
        }
    ]
    assert "fernet-token" not in response.text
