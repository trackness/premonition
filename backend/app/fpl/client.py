import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from typing import Annotated, Any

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

ENTRY_URL = "https://fantasy.premierleague.com/api/entry/{entry_id}/"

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
        """Send once, within the host's rate: for a request that must never be sent again.

        A 503 or an HTML page raises `FplGameUpdating`. Any other answer is returned,
        whatever its status.
        """
        async with self._limiters[httpx2.URL(url).host]:
            response = await self._client.request(
                method, url, data=data, headers=headers
            )
        types = response.headers.get_list("content-type")
        is_page = any(type_.startswith("text/html") for type_ in types)
        if response.status_code == 503 or is_page:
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
            if response.status_code == 429 or response.is_server_error:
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

    async def read_json(
        self, url: str, headers: Mapping[str, str] | None = None
    ) -> Any:
        """The decoded answer of `url`, read with retries. An error status is raised."""
        response = await self.get_with_retries(url, headers=headers)
        response.raise_for_status()
        return response.json()

    async def read_json_if_any(self, url: str) -> Any | None:
        """As `read_json`, but `None` for a 404: FPL has nothing at `url`, yet or any more."""
        try:
            return await self.read_json(url)
        except httpx2.HTTPStatusError as error:
            if error.response.status_code != 404:
                raise

    async def read_entry(self, entry_id: int) -> Any:
        """The page of an entry, `entry/{id}/`: it also gives its place in its leagues."""
        return await self.read_json(ENTRY_URL.format(entry_id=entry_id))


class OneSyncFplClient(FplClient):
    """An `FplClient` for the length of one sync: it asks for the page of an entry once."""

    def __init__(self, fpl: FplClient) -> None:
        super().__init__(fpl._client, fpl._limiters, fpl._sleep)
        self._entries: dict[int, Any] = {}

    async def read_entry(self, entry_id: int) -> Any:
        if entry_id not in self._entries:
            self._entries[entry_id] = await super().read_entry(entry_id)
        return self._entries[entry_id]


def get_fpl_client(
    client: HttpClientDep, limiters: RateLimitersDep, sleep: RetrySleepDep
) -> FplClient:
    return FplClient(client, limiters, sleep)


FplClientDep = Annotated[FplClient, Depends(get_fpl_client, scope="lifespan")]
