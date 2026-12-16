def test_gameweeks_are_empty_before_the_first_sync(client):
    response = client.get("/api/fpl/gameweeks")
    assert response.status_code == 200
    assert response.json() == []
