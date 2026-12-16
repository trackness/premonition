def test_the_demo_season_is_not_available_yet(client):
    response = client.get("/api/fixtures/demo-season")
    assert response.status_code == 501
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json() == {
        "type": "about:blank",
        "title": "Not Implemented",
        "status": 501,
    }
    schema = client.get("/api/openapi.json").json()
    operation = schema["paths"]["/api/fixtures/demo-season"]["get"]
    assert "200" not in operation["responses"]
