from datetime import UTC, datetime, timedelta

from app.fpl.freshness import current_time
from app.fpl.models import Gameweek


def test_the_summary_has_no_next_gameweek_before_the_first_sync(client):
    response = client.get("/api/dashboard/summary")
    assert response.status_code == 200
    assert response.json() == {"next_gameweek": None, "vault_status": "MISSING_KEY"}


def test_the_summary_names_the_next_gameweek_after_a_deadline_without_a_sync(
    app, client, session_factory
):
    with session_factory.begin() as session:
        session.add_all(
            Gameweek(
                id=id,
                name=f"Gameweek {id}",
                deadline_time=datetime(2026, month, day, hour, minute, tzinfo=UTC),
                # As the last sync, before the deadline of 2, left them.
                is_current=id == 1,
                is_next=id == 2,
                finished=id == 1,
                data_checked=id == 1,
            )
            # Rescheduled: the deadline of 4 comes before that of 3.
            for id, month, day, hour, minute in [
                (1, 8, 15, 17, 30),
                (2, 8, 29, 12, 15),
                (3, 9, 12, 10, 0),
                (4, 9, 5, 10, 45),
            ]
        )

    def next_at(now):
        app.dependency_overrides[current_time] = lambda: now
        return client.get("/api/dashboard/summary").json()["next_gameweek"]

    deadline = datetime(2026, 8, 29, 12, 15, tzinfo=UTC)

    assert [next_at(deadline - timedelta(seconds=1)), next_at(deadline)] == [
        {"id": 2, "name": "Gameweek 2", "deadline_time": "2026-08-29T12:15:00Z"},
        {"id": 4, "name": "Gameweek 4", "deadline_time": "2026-09-05T10:45:00Z"},
    ]


def test_the_summary_has_no_next_gameweek_once_the_last_deadline_passes(
    app, client, session_factory
):
    with session_factory.begin() as session:
        session.add_all(
            Gameweek(
                id=id,
                name=f"Gameweek {id}",
                deadline_time=datetime(2027, 5, day, 13, 30, tzinfo=UTC),
                # As the last sync, before the deadline of 38, left them.
                is_current=id == 37,
                is_next=id == 38,
                finished=id == 37,
                data_checked=id == 37,
            )
            for id, day in [(37, 23), (38, 30)]
        )

    def next_at(now):
        app.dependency_overrides[current_time] = lambda: now
        return client.get("/api/dashboard/summary").json()["next_gameweek"]

    deadline = datetime(2027, 5, 30, 13, 30, tzinfo=UTC)

    assert [next_at(deadline - timedelta(seconds=1)), next_at(deadline)] == [
        {"id": 38, "name": "Gameweek 38", "deadline_time": "2027-05-30T13:30:00Z"},
        None,
    ]
