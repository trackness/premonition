from datetime import UTC, datetime

import pytest

from app.solver.models import SolveRun, SolveStatus


def test_solve_runs_are_empty_before_the_first_run(client):
    response = client.get("/api/solver/runs")
    assert response.status_code == 200
    assert response.json() == []


def test_solve_runs_list_the_newest_first_up_to_the_limit(client, session_factory):
    created = datetime(2026, 8, 1, tzinfo=UTC)
    with session_factory.begin() as session:
        session.add_all(
            SolveRun(status=SolveStatus.QUEUED, params={}, created_at=created)
            for _ in range(3)
        )
    response = client.get("/api/solver/runs", params={"limit": 2})
    assert [run["id"] for run in response.json()] == [3, 2]
    assert response.json()[0] == {
        "id": 3,
        "status": "queued",
        "created_at": "2026-08-01T00:00:00Z",
        "started_at": None,
        "completed_at": None,
    }


@pytest.mark.parametrize("limit", [0, 101])
def test_solve_runs_reject_a_limit_outside_1_to_100(client, limit):
    response = client.get("/api/solver/runs", params={"limit": limit})
    assert response.status_code == 422
    assert response.json()["errors"][0]["pointer"] == "#/limit"


def test_solve_runs_list_twenty_by_default(client, session_factory):
    created = datetime(2026, 8, 1, tzinfo=UTC)
    with session_factory.begin() as session:
        session.add_all(
            SolveRun(status=SolveStatus.QUEUED, params={}, created_at=created)
            for _ in range(21)
        )
    ids = [run["id"] for run in client.get("/api/solver/runs").json()]
    assert len(ids) == 20
    assert ids[0] == 21
