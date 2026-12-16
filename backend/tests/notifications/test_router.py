def test_sinks_are_empty_before_the_first_sink(client):
    response = client.get("/api/notifications/sinks")
    assert response.status_code == 200
    assert response.json() == []
