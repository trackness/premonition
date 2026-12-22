import asyncio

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
