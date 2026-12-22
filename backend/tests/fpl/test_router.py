from contextlib import contextmanager
from datetime import UTC, datetime
from unittest.mock import ANY

from fastapi.testclient import TestClient
from sqlalchemy import event

from app.db import get_read_engine
from app.fpl.models import Gameweek
from app.settings import SettingsDep
from app.sync.models import CollectorSnapshot, CollectorStatus


@contextmanager
def reversed_read_engine(settings: SettingsDep):
    """The read engine, with SQLite reversing any row order a query does not state."""
    with get_read_engine(settings) as engine:

        @event.listens_for(engine, "connect")
        def reverse(dbapi_connection, connection_record):
            dbapi_connection.execute("PRAGMA reverse_unordered_selects=ON")

        yield engine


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


def test_gameweeks_are_listed_in_id_order_whatever_order_the_database_returns(
    app, session_factory
):
    with session_factory.begin() as session:
        session.add_all(
            Gameweek(
                id=id,
                name=f"Gameweek {id}",
                deadline_time=datetime(2026, 8, day, 10, 0, tzinfo=UTC),
                is_current=False,
                is_next=False,
                finished=False,
                data_checked=False,
            )
            # By name or by deadline, the order differs from the order by id.
            for id, day in [(10, 1), (1, 15), (2, 22)]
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
    app.dependency_overrides[get_read_engine] = reversed_read_engine
    with TestClient(app) as client:
        items = client.get("/api/fpl/gameweeks").json()["items"]
    assert [gameweek["id"] for gameweek in items] == [1, 2, 10]


def test_gameweeks_have_no_items_while_nothing_has_been_synced(client, session_factory):
    with session_factory.begin() as session:
        session.add(
            Gameweek(
                id=1,
                name="Gameweek 1",
                deadline_time=datetime(2026, 8, 15, 17, 30, tzinfo=UTC),
                is_current=False,
                is_next=False,
                finished=False,
                data_checked=False,
            )
        )
        session.add(
            CollectorSnapshot(
                name="bootstrap-static",
                fetched_at=None,
                expires_at=None,
                status=CollectorStatus.FAILED,
                detail=None,
            )
        )
    assert client.get("/api/fpl/gameweeks").json() == {
        "state": "not_synced",
        "items": [],
        "fetched_at": None,
        "stale": False,
    }


def test_gameweeks_are_not_collected_when_only_another_collection_has_been_fetched(
    client, session_factory
):
    with session_factory.begin() as session:
        session.add(
            Gameweek(
                id=1,
                name="Gameweek 1",
                deadline_time=datetime(2026, 8, 15, 17, 30, tzinfo=UTC),
                is_current=False,
                is_next=False,
                finished=False,
                data_checked=False,
            )
        )
        session.add_all(
            [
                CollectorSnapshot(
                    name="bootstrap-static",
                    fetched_at=None,
                    expires_at=None,
                    status=CollectorStatus.FAILED,
                    detail=None,
                ),
                # A collector that has since failed has still synced something.
                CollectorSnapshot(
                    name="set-piece-notes",
                    fetched_at=datetime(2026, 8, 14, 9, 30, tzinfo=UTC),
                    expires_at=None,
                    status=CollectorStatus.FAILED,
                    detail=None,
                ),
            ]
        )
    assert client.get("/api/fpl/gameweeks").json() == {
        "state": "not_collected",
        "items": [],
        "fetched_at": None,
        "stale": False,
    }
