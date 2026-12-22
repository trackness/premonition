import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from typing import Annotated

import httpx2
from fastapi import Depends
from tenacity import (
    AsyncRetrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)

from app.http_client import (
    FplGameUpdating,
    HttpClientDep,
    RateLimiters,
    RateLimitersDep,
)

Sleep = Callable[[float], Awaitable[None]]


async def get_retry_sleep() -> AsyncIterator[Sleep]:
    """What waits between the attempts of a request that is sent again."""
    yield asyncio.sleep


RetrySleepDep = Annotated[Sleep, Depends(get_retry_sleep, scope="lifespan")]


class FplClient:
    def __init__(
        self, client: httpx2.AsyncClient, limiters: RateLimiters, sleep: Sleep
    ) -> None:
        self._client = client
        self._limiters = limiters
        self._sleep = sleep

    async def request(
        self,
        method: str,
        url: str,
        data: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> httpx2.Response:
        """Send once, within the host's rate, and return the answer whatever its status.

        A 503 or an HTML page raises `FplGameUpdating` instead.
        For a request that must never be sent again.
        """
        async with self._limiters[httpx2.URL(url).host]:
            response = await self._client.request(
                method, url, data=data, headers=headers
            )
        content_type = response.headers.get("content-type", "")
        if response.status_code == 503 or content_type.startswith("text/html"):
            raise FplGameUpdating
        return response

    async def get_with_retries(
        self, url: str, headers: Mapping[str, str] | None = None
    ) -> httpx2.Response:
        """Read with GET, sending again after a failure that may pass: three attempts.

        `FplGameUpdating` is raised at once. After the last attempt the `httpx2` error is raised.
        """

        async def get() -> httpx2.Response:
            response = await self.request("GET", url, headers=headers)
            status = response.status_code
            if status == 429 or response.is_server_error:
                response.raise_for_status()
            return response

        retrying = AsyncRetrying(
            sleep=self._sleep,
            retry=retry_if_exception_type(
                (httpx2.TransportError, httpx2.HTTPStatusError)
            ),
            stop=stop_after_attempt(3),
            wait=wait_exponential_jitter(),
            reraise=True,
        )
        return await retrying(get)


def get_fpl_client(
    client: HttpClientDep, limiters: RateLimitersDep, sleep: RetrySleepDep
) -> FplClient:
    return FplClient(client, limiters, sleep)


FplClientDep = Annotated[FplClient, Depends(get_fpl_client, scope="lifespan")]
