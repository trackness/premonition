from datetime import UTC, datetime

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
