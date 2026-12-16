def test_projections_are_empty_before_the_first_projection(client):
    response = client.get("/api/projections", params={"gameweek": 1})
    assert response.status_code == 200
    assert response.json() == []


def test_projections_reject_gameweek_39(client):
    response = client.get("/api/projections", params={"gameweek": 39})
    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["errors"][0]["location"] == "query"
    assert response.json()["errors"][0]["pointer"] == "#/gameweek"
