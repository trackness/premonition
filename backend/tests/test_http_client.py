from http import HTTPStatus

import httpx2
import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient

from app.http_client import HttpClientDep, get_http_client

router = APIRouter()


@router.get("/test/upstream")
async def call_upstream(client: HttpClientDep) -> dict[str, str]:
    response = await client.get("https://upstream.test/resource")
    response.raise_for_status()
    return {"status": "ok"}


def refuse(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ConnectError("connection refused", request=request)


def stall(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ReadTimeout("upstream too slow", request=request)


def unavailable(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(503)


@pytest.mark.parametrize(
    ("handler", "status"),
    [(refuse, 502), (stall, 504), (unavailable, 502)],
    ids=["connection-failure", "timeout", "upstream-status"],
)
def test_outbound_failures_become_logged_problems(app, logs, handler, status):
    app.include_router(router)

    async def mocked_client():
        async with httpx2.AsyncClient(
            transport=httpx2.MockTransport(handler)
        ) as client:
            yield client

    app.dependency_overrides[get_http_client] = mocked_client
    with TestClient(app) as client:
        response = client.get("/test/upstream")
    assert response.status_code == status
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json() == {
        "type": "about:blank",
        "title": HTTPStatus(status).phrase,
        "status": status,
    }
    (failure,) = [
        record for record in logs() if record["event"] == "outbound request failed"
    ]
    assert "exception" in failure
