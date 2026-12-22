import asyncio
from typing import Any
from urllib.parse import parse_qs

import httpx2
from fastapi import APIRouter
from fastapi.testclient import TestClient

from app.fpl.client import FplClientDep
from app.http_client import get_rate_limiters

# Six requests to each host: one more than it may get at once.
FPL_REQUESTS = [
    ("GET", f"https://fantasy.premierleague.com/api/entry/{entry}/")
    for entry in range(90_000_001, 90_000_007)
]
TOKEN_REQUESTS = [("POST", "https://account.premierleague.com/as/token")] * 6

router = APIRouter()


@router.get("/test/send")
async def send_all(client: FplClientDep) -> list[float]:
    """Send every request at once and report how long each took."""
    loop = asyncio.get_running_loop()
    start = loop.time()

    async def send(method: str, url: str) -> float:
        await client.request(method, url)
        return loop.time() - start

    requests = FPL_REQUESTS + TOKEN_REQUESTS
    return await asyncio.gather(*(send(*request) for request in requests))


def test_requests_beyond_a_hosts_rate_wait_and_another_host_does_not(app, offline_fpl):
    del app.dependency_overrides[get_rate_limiters]
    app.include_router(router)
    for method, url in FPL_REQUESTS + TOKEN_REQUESTS:
        offline_fpl.answer(url, httpx2.Response(200), method=method)

    with TestClient(app) as client:
        seconds = client.get("/test/send").json()

    # 5 a second for each host: five go at once and the sixth 0.2 s later.
    for host in (seconds[:6], seconds[6:]):
        *at_once, sixth = sorted(host)
        assert max(at_once) < 0.1
        assert 0.19 <= sixth < 0.35
    assert sorted(
        (request.method, str(request.url)) for request in offline_fpl.requests
    ) == sorted(FPL_REQUESTS + TOKEN_REQUESTS)


TOKEN_URL = "https://account.premierleague.com/as/token"
ME_URL = "https://fantasy.premierleague.com/api/me/"
# A refresh grant and its answer, as RFC 6749 sections 6 and 5.1 give them.
REFRESH_GRANT = {
    "grant_type": "refresh_token",
    "refresh_token": "made-up-refresh-token",
    "client_id": "made-up-client",
}
TOKENS = {
    "access_token": "made-up-access-token",
    "token_type": "Bearer",
    "expires_in": 28800,
    "refresh_token": "made-up-next-refresh-token",
}
ME = {"player": {"entry": 90_000_001}}


@router.get("/test/me")
async def refresh_and_read_me(client: FplClientDep) -> list[Any]:
    """Refresh the token, read `me/` with it and hand back both answers."""
    token = await client.request("POST", TOKEN_URL, data=REFRESH_GRANT)
    access = token.json()["access_token"]
    me = await client.request(
        "GET", ME_URL, headers={"X-Api-Authorization": f"Bearer {access}"}
    )
    return [token.json(), me.json()]


def test_a_request_carries_its_form_and_headers_and_returns_the_answer(
    app, offline_fpl
):
    app.include_router(router)
    offline_fpl.answer(TOKEN_URL, httpx2.Response(200, json=TOKENS), method="POST")
    offline_fpl.answer(ME_URL, httpx2.Response(200, json=ME))

    with TestClient(app) as client:
        answers = client.get("/test/me").json()

    token_request, me_request = offline_fpl.requests
    assert parse_qs(token_request.content.decode()) == {
        name: [value] for name, value in REFRESH_GRANT.items()
    }
    assert (
        me_request.headers.get("X-Api-Authorization") == "Bearer made-up-access-token"
    )
    assert answers == [TOKENS, ME]
