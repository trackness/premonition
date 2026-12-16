from datetime import UTC, datetime

from app.fpl.models import Gameweek


def test_the_summary_has_no_next_gameweek_before_the_first_sync(client):
    response = client.get("/api/dashboard/summary")
    assert response.status_code == 200
    assert response.json() == {"next_gameweek": None, "vault_status": "MISSING_KEY"}


def test_the_summary_names_the_next_gameweek(client, session_factory):
    deadline = datetime(2026, 8, 22, 10, 0, tzinfo=UTC)
    with session_factory.begin() as session:
        session.add_all(
            Gameweek(
                id=id,
                name=f"Gameweek {id}",
                deadline_time=deadline,
                is_current=id == 1,
                is_next=id == 2,
                finished=id == 1,
                data_checked=id == 1,
            )
            for id in (1, 2)
        )
    assert client.get("/api/dashboard/summary").json()["next_gameweek"] == {
        "id": 2,
        "name": "Gameweek 2",
        "deadline_time": "2026-08-22T10:00:00Z",
    }
