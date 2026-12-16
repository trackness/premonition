def test_projections_are_empty_before_the_first_projection(client):
    response = client.get("/api/projections", params={"gameweek": 1})
    assert response.status_code == 200
    assert response.json() == []
