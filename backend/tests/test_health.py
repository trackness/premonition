from app.project import PROJECT_NAME


def test_healthz_answers_ok(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_application_is_titled_with_the_project_name(app):
    assert app.openapi()["info"]["title"] == PROJECT_NAME
