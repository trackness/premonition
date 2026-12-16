from datetime import UTC, datetime

from app.calibration.models import CalibrationEntry
from app.fpl.models import Gameweek


def test_the_ledger_is_empty_before_the_first_gameweek_is_recorded(client):
    response = client.get("/api/calibration/ledger")
    assert response.status_code == 200
    assert response.json() == []


def test_the_ledger_lists_gameweeks_in_order(client, session_factory):
    recorded = datetime(2026, 8, 30, tzinfo=UTC)
    with session_factory.begin() as session:
        session.add_all(
            Gameweek(
                id=id,
                name=f"Gameweek {id}",
                deadline_time=recorded,
                is_current=False,
                is_next=False,
                finished=True,
                data_checked=True,
            )
            for id in (1, 2)
        )
        session.flush()
        session.add_all(
            CalibrationEntry(
                gameweek_id=id,
                projected_points=60.5,
                actual_points=58.0,
                rmse=2.5,
                regret=1.5,
                recorded_at=recorded,
            )
            for id in (2, 1)
        )
    assert client.get("/api/calibration/ledger").json() == [
        {
            "gameweek_id": id,
            "projected_points": 60.5,
            "actual_points": 58.0,
            "rmse": 2.5,
            "regret": 1.5,
            "recorded_at": "2026-08-30T00:00:00Z",
        }
        for id in (1, 2)
    ]
