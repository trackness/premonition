from datetime import UTC, datetime
from unittest.mock import ANY

from app.fpl.models import Gameweek
from app.sync.models import CollectorSnapshot, CollectorStatus


def test_gameweeks_are_empty_before_the_first_sync(client):
    response = client.get("/api/fpl/gameweeks")
    assert response.status_code == 200
    assert response.json() == {
        "state": "not_synced",
        "items": [],
        "fetched_at": None,
        "stale": False,
    }


def test_gameweeks_are_not_synced_when_no_collector_has_fetched(
    client, session_factory
):
    with session_factory.begin() as session:
        session.add_all(
            CollectorSnapshot(
                name=name,
                fetched_at=None,
                expires_at=None,
                status=status,
                detail=None,
            )
            for name, status in [
                ("bootstrap-static", CollectorStatus.FAILED),
                ("fixtures", CollectorStatus.PAUSED),
            ]
        )
    assert client.get("/api/fpl/gameweeks").json() == {
        "state": "not_synced",
        "items": [],
        "fetched_at": None,
        "stale": False,
    }


def test_gameweeks_report_provisional_until_data_is_checked(client, session_factory):
    deadline = datetime(2026, 8, 22, 10, 0, tzinfo=UTC)
    with session_factory.begin() as session:
        session.add_all(
            Gameweek(
                id=id,
                name=f"Gameweek {id}",
                deadline_time=deadline,
                is_current=False,
                is_next=False,
                finished=True,
                data_checked=data_checked,
            )
            for id, data_checked in [(2, True), (1, False)]
        )
        session.add(
            CollectorSnapshot(
                name="bootstrap-static",
                fetched_at=datetime(2026, 8, 23, 9, 30, tzinfo=UTC),
                expires_at=None,
                status=CollectorStatus.OK,
                detail=None,
            )
        )
    assert client.get("/api/fpl/gameweeks").json() == {
        "state": "ok",
        "items": [
            {
                "id": 1,
                "name": "Gameweek 1",
                "deadline_time": "2026-08-22T10:00:00Z",
                "finished": True,
                "data_checked": False,
                "status": "PROVISIONAL",
            },
            {
                "id": 2,
                "name": "Gameweek 2",
                "deadline_time": "2026-08-22T10:00:00Z",
                "finished": True,
                "data_checked": True,
                "status": "FINALIZED",
            },
        ],
        "fetched_at": "2026-08-23T09:30:00Z",
        "stale": ANY,
    }
