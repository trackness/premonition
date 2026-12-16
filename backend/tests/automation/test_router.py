def test_scheduled_rules_are_empty_before_the_first_rule(client):
    response = client.get("/api/automation/rules")
    assert response.status_code == 200
    assert response.json() == []
