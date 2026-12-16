import json

import pytest
from fastapi.testclient import TestClient

from app.project import PROJECT_SLUG


def served(client):
    response = client.get("/runtime-config.js")
    assert (response.headers["content-type"], response.headers["cache-control"]) == (
        "text/javascript; charset=utf-8",
        "no-cache",
    )
    script = response.text.removeprefix("window.__RUNTIME_CONFIG__ = ")
    return json.loads(script.removesuffix(";\n"))["telemetry"]


def test_without_browser_destinations_the_endpoints_are_null(client):
    assert served(client) == {
        "logsEndpoint": None,
        "tracesEndpoint": None,
        "serviceName": f"{PROJECT_SLUG}-web",
    }


def test_the_browser_gets_its_destinations_and_a_name_of_its_own(app, monkeypatch):
    destinations = {
        "FRONTEND_OTEL_LOGS_ENDPOINT": "https://otel.example.test/v1/logs",
        "FRONTEND_OTEL_TRACES_ENDPOINT": "https://otel.example.test/v1/traces",
    }
    env = {"OTEL_RESOURCE_ATTRIBUTES": "service.name=shop", **destinations}
    for variable, value in env.items():
        monkeypatch.setenv(variable, value)
    with TestClient(app) as client:
        assert served(client) == {
            "logsEndpoint": destinations["FRONTEND_OTEL_LOGS_ENDPOINT"],
            "tracesEndpoint": destinations["FRONTEND_OTEL_TRACES_ENDPOINT"],
            "serviceName": "shop-web",
        }


def test_a_destination_with_credentials_stops_startup(app, monkeypatch):
    monkeypatch.setenv(
        "FRONTEND_OTEL_LOGS_ENDPOINT", "https://user:SENTINEL@otel.example.test"
    )
    with (
        pytest.raises(ValueError, match="must not carry credentials") as error,
        TestClient(app),
    ):
        pass
    assert "SENTINEL" not in str(error.value)
