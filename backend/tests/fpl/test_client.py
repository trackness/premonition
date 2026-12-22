import asyncio
import contextlib
from collections import Counter
from typing import Any
from unittest import mock
from urllib.parse import parse_qs

import httpx2
from fastapi import APIRouter
from fastapi.testclient import TestClient

from app.fpl.client import FplClientDep, OneSyncFplClient, get_retry_sleep
from app.http_client import FplGameUpdating, get_rate_limiters

# Six requests to each host: one more than it may get at once.
FPL_REQUESTS = [
    ("GET", f"https://fantasy.premierleague.com/api/entry/{entry}/")
    for entry in range(90_000_001, 90_000_007)
]
TOKEN_REQUESTS = [("POST", "https://account.premierleague.com/as/token")] * 6

router = APIRouter()


@router.get("/test/send")
async def send_all(client: FplClientDep) -> list[float]:
    """Send every request at once and report how long each took.

    The loop's clock stands still until the route steps it, so the machine's speed
    is not in the times.
    """
    loop = asyncio.get_running_loop()
    start = now = loop.time()

    async def send(method: str, url: str) -> float:
        await client.request(method, url)
        return loop.time() - start

    requests = FPL_REQUESTS + TOKEN_REQUESTS
    with mock.patch.object(loop, "time", lambda: now):
        sends = asyncio.gather(*(send(*request) for request in requests))
        while not sends.done():
            assert now - start < 1, "a request never finished"
            # No request here waits for a thread or a socket, so a fixed number
            # of turns of the loop runs all that can run before the next step.
            for _ in range(100):
                await asyncio.sleep(0)
            # A power of two, so that the times add up without rounding.
            now += 1 / 1024
        return await sends


@router.get("/test/entries")
async def read_entries(client: FplClientDep) -> list[str]:
    """Read the pages of two entries, and the first one again, in one sync."""
    fpl = OneSyncFplClient(client)
    entries = (90_000_001, 90_000_002, 90_000_001)
    return [(await fpl.read_entry(entry))["name"] for entry in entries]


def test_an_entry_connected_during_a_sync_gets_its_own_page(app, offline_fpl):
    app.include_router(router)
    for entry, name in ((90_000_001, "First"), (90_000_002, "Second")):
        url = f"https://fantasy.premierleague.com/api/entry/{entry}/"
        offline_fpl.answer(url, httpx2.Response(200, json={"name": name}))

    with TestClient(app) as client:
        assert client.get("/test/entries").json() == ["First", "Second", "First"]


def test_requests_beyond_a_hosts_rate_wait_and_another_host_does_not(app, offline_fpl):
    del app.dependency_overrides[get_rate_limiters]
    app.include_router(router)
    for method, url in FPL_REQUESTS + TOKEN_REQUESTS:
        offline_fpl.answer(url, httpx2.Response(200), method=method)

    with TestClient(app) as client:
        seconds = client.get("/test/send").json()

    # 5 a second for each host: five go at once and the sixth 0.2 s later, which
    # is seen at the first step of the clock from then on.
    for host in (seconds[:6], seconds[6:]):
        *at_once, sixth = sorted(host)
        assert max(at_once) < 0.1
        assert 0.2 <= sixth < 0.201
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


REFUSED = httpx2.ConnectError("refused")
STALLED = httpx2.ReadTimeout("too slow")
DISCONNECTED = httpx2.RemoteProtocolError(
    "Server disconnected without sending a response."
)
ANSWER = httpx2.Response(200, text="the answer")


def status(code: int) -> httpx2.Response:
    return httpx2.Response(code)


# What FPL answers in turn, how often it is then asked, and what the caller gets.
# Where the attempts run out, one more would have succeeded.
RETRIED = [
    ([REFUSED, STALLED, ANSWER], 3, "200 the answer"),
    ([DISCONNECTED, DISCONNECTED, ANSWER], 3, "200 the answer"),
    ([status(429), status(500), ANSWER], 3, "200 the answer"),
    ([status(504), status(520), ANSWER], 3, "200 the answer"),
    ([REFUSED, REFUSED, REFUSED, ANSWER], 3, "ConnectError"),
    ([STALLED, STALLED, STALLED, ANSWER], 3, "ReadTimeout"),
    ([status(502), status(502), status(502), ANSWER], 3, "HTTPStatusError 502"),
]
NOT_RETRIED = [
    ([status(503), ANSWER], 1, "FplGameUpdating"),
    ([status(404), ANSWER], 1, "404 "),
]
# Faults in the program, raised while sending: waiting cannot mend them.
FAULTS = [
    ([RuntimeError("closed"), ANSWER], 1, "RuntimeError: closed"),
    ([TypeError("not a header"), ANSWER], 1, "TypeError: not a header"),
]
SENT_ONCE = [
    ([REFUSED, ANSWER], 1, "ConnectError"),
    ([status(500), ANSWER], 1, "500 "),
]
READ_URLS = [
    f"https://fantasy.premierleague.com/api/entry/{90_000_001 + number}/"
    for number in range(len(RETRIED + NOT_RETRIED + FAULTS + SENT_ONCE))
]


@router.get("/test/failures")
async def read_through_failures(client: FplClientDep) -> list[str]:
    """Ask for each URL in turn and say what came of it."""
    outcomes = []
    for number, url in enumerate(READ_URLS):
        try:
            if number < len(RETRIED + NOT_RETRIED + FAULTS):
                response = await client.get_with_retries(url, headers={"x-read": "1"})
            else:
                response = await client.request("GET", url)
        except FplGameUpdating:
            outcomes.append("FplGameUpdating")
        except httpx2.HTTPStatusError as error:
            outcomes.append(f"HTTPStatusError {error.response.status_code}")
        except httpx2.HTTPError as error:
            outcomes.append(type(error).__name__)
        except (RuntimeError, TypeError) as error:
            outcomes.append(f"{type(error).__name__}: {error}")
        else:
            outcomes.append(f"{response.status_code} {response.text}")
    return outcomes


@router.get("/test/needs-fpl")
async def answer_from_fpl(client: FplClientDep, sign_in: bool) -> int:
    """Read `me/`, or refresh the sign-in, and hand back the status FPL gave."""
    if sign_in:
        response = await client.request("POST", TOKEN_URL, data=REFRESH_GRANT)
    else:
        response = await client.get_with_retries(ME_URL)
    return response.status_code


UPDATING = httpx2.Response(503, json="The game is being updated.")


def page(code: int) -> httpx2.Response:
    html = "<!DOCTYPE html><html><body>The game is being updated.</body></html>"
    return httpx2.Response(code, html=html)


def test_an_answer_that_needs_fpl_while_it_updates_the_game_is_a_503_that_says_so(
    app, offline_fpl
):
    app.include_router(router)
    paused = (503, "application/problem+json", "FPL_GAME_UPDATING", 1)
    refused = httpx2.Response(400, json={"error": "invalid_grant"})
    # Whether it is the sign-in, what FPL answers, and what comes of it: status,
    # media type, the problem's detail or FPL's status, and the requests sent.
    cases = [
        (False, UPDATING, paused),
        (False, page(200), paused),
        (False, page(500), paused),
        (True, UPDATING, paused),
        (True, page(200), paused),
        (True, page(400), paused),
        (True, refused, (200, "application/json", 400, 1)),
    ]
    outcomes = []

    with TestClient(app) as client:
        for sign_in, answer, _ in cases:
            # A second request would get through.
            offline_fpl.answer(ME_URL, answer, httpx2.Response(200, json=ME))
            offline_fpl.answer(
                TOKEN_URL, answer, httpx2.Response(200, json=TOKENS), method="POST"
            )
            sent_before = len(offline_fpl.requests)
            response = client.get("/test/needs-fpl", params={"sign_in": sign_in})
            body = response.json()
            outcomes.append(
                (
                    response.status_code,
                    response.headers["content-type"],
                    body.get("detail") if response.is_error else body,
                    len(offline_fpl.requests) - sent_before,
                )
            )

    assert outcomes == [outcome for _, _, outcome in cases]


class CountingLimiter(contextlib.AbstractAsyncContextManager):
    entered = 0

    async def __aenter__(self) -> None:
        self.entered += 1

    async def __aexit__(self, *exc_info: object) -> None:
        pass


def test_a_read_that_fails_is_sent_again_after_growing_random_waits(
    app, offline_fpl, retry_waits
):
    limiter = CountingLimiter()

    async def counting_limiters():
        yield {"fantasy.premierleague.com": limiter}

    app.dependency_overrides[get_rate_limiters] = counting_limiters
    app.include_router(router)
    cases = RETRIED + NOT_RETRIED + FAULTS + SENT_ONCE
    for url, (answers, _, _) in zip(READ_URLS, cases, strict=True):
        offline_fpl.answer(url, *answers)

    with TestClient(app) as client:
        outcomes = client.get("/test/failures").json()

    assert outcomes == [outcome for _, _, outcome in cases]
    asked = Counter(str(request.url) for request in offline_fpl.requests)
    assert [asked[url] for url in READ_URLS] == [attempts for _, attempts, _ in cases]
    # A 503 says that FPL is updating the game: the caller can tell it from every
    # other failure, and it is not sent again.
    updating = len(RETRIED)
    assert (outcomes[updating], asked[READ_URLS[updating]]) == ("FplGameUpdating", 1)
    # Every attempt carries the caller's headers and counts against the rate limit.
    with_headers = sum(r.headers.get("x-read") == "1" for r in offline_fpl.requests)
    with_retries = RETRIED + NOT_RETRIED + FAULTS
    assert with_headers == sum(attempts for _, attempts, _ in with_retries)
    assert limiter.entered == len(offline_fpl.requests)
    # Two waits for each read that was sent three times: longer the second time, never alike.
    first, second = retry_waits[::2], retry_waits[1::2]
    assert len(first) == len(second) == len(RETRIED)
    assert all(0 < short < long for short, long in zip(first, second, strict=True))
    assert len(set(first)) == len(set(second)) == len(RETRIED)

    # Outside the tests the waits are slept.
    async def real_sleep():
        return await anext(get_retry_sleep())

    assert asyncio.run(real_sleep()) is asyncio.sleep
