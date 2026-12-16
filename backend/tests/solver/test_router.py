def test_solve_runs_are_empty_before_the_first_run(client):
    response = client.get("/api/solver/runs")
    assert response.status_code == 200
    assert response.json() == []
