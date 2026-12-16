def test_the_ledger_is_empty_before_the_first_gameweek_is_recorded(client):
    response = client.get("/api/calibration/ledger")
    assert response.status_code == 200
    assert response.json() == []
