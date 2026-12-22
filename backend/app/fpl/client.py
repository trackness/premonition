from typing import Annotated

import httpx2
from fastapi import Depends

from app.http_client import HttpClientDep, RateLimitersDep


class FplClient:
    async def request(self, method: str, url: str) -> httpx2.Response:
        return httpx2.Response(200)


def get_fpl_client(client: HttpClientDep, limiters: RateLimitersDep) -> FplClient:
    return FplClient()


FplClientDep = Annotated[FplClient, Depends(get_fpl_client, scope="lifespan")]
