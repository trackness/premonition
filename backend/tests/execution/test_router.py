def test_the_execution_audit_is_empty_before_the_first_execution(client):
    response = client.get("/api/execution/audit")
    assert response.status_code == 200
    assert response.json() == []
