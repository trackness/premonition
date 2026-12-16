from datetime import UTC, datetime

from app.sync.models import CollectorSnapshot, CollectorStatus


def test_collectors_are_empty_before_the_first_sync(client):
    response = client.get("/api/sync/collectors")
    assert response.status_code == 200
    assert response.json() == []


def test_collectors_list_by_name(client, session_factory):
    fetched = datetime(2026, 8, 1, tzinfo=UTC)
    with session_factory.begin() as session:
        session.add_all(
            [
                CollectorSnapshot(
                    name="fpl",
                    fetched_at=fetched,
                    expires_at=None,
                    status=CollectorStatus.OK,
                    detail=None,
                ),
                CollectorSnapshot(
                    name="elo",
                    fetched_at=None,
                    expires_at=None,
                    status=CollectorStatus.PAUSED,
                    detail="paused",
                ),
            ]
        )
    assert client.get("/api/sync/collectors").json() == [
        {
            "name": "elo",
            "fetched_at": None,
            "expires_at": None,
            "status": "paused",
            "detail": "paused",
        },
        {
            "name": "fpl",
            "fetched_at": "2026-08-01T00:00:00Z",
            "expires_at": None,
            "status": "ok",
            "detail": None,
        },
    ]
