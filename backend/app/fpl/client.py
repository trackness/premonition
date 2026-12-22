from collections.abc import Mapping
from typing import Annotated

import httpx2
from fastapi import Depends

from app.http_client import HttpClientDep, RateLimiters, RateLimitersDep


class FplClient:
    def __init__(self, client: httpx2.AsyncClient, limiters: RateLimiters) -> None:
        self._client = client
        self._limiters = limiters

    async def request(
        self,
        method: str,
        url: str,
        *,
        data: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> httpx2.Response:
        async with self._limiters[httpx2.URL(url).host]:
            return await self._client.request(method, url, data=data, headers=headers)


def get_fpl_client(client: HttpClientDep, limiters: RateLimitersDep) -> FplClient:
    return FplClient(client, limiters)


FplClientDep = Annotated[FplClient, Depends(get_fpl_client, scope="lifespan")]
