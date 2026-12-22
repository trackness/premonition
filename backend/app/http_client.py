from collections.abc import AsyncIterator, Mapping
from contextlib import AbstractAsyncContextManager
from typing import Annotated

import httpx2
import structlog
from aiolimiter import AsyncLimiter
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse

from app.problems import problem

logger = structlog.get_logger(__name__)


async def get_http_client() -> AsyncIterator[httpx2.AsyncClient]:
    async with httpx2.AsyncClient() as client:
        yield client


HttpClientDep = Annotated[
    httpx2.AsyncClient, Depends(get_http_client, scope="lifespan")
]

# By host: a request to a host is sent inside its limiter.
RateLimiters = Mapping[str, AbstractAsyncContextManager[None]]


async def get_rate_limiters() -> AsyncIterator[RateLimiters]:
    # 5 requests a second for each host; FPL publishes no limit.
    hosts = ("fantasy.premierleague.com", "account.premierleague.com")
    yield {host: AsyncLimiter(5, 1) for host in hosts}


RateLimitersDep = Annotated[RateLimiters, Depends(get_rate_limiters, scope="lifespan")]


class FplGameUpdating(Exception):
    """FPL answered that the game is being updated."""


def add_outbound_error_handlers(app: FastAPI) -> None:
    """Map an unhandled outbound failure to a problem with no upstream details.

    `FplGameUpdating` is a 503 with the detail `FPL_GAME_UPDATING`, a timeout a 504 and
    any other `httpx2.HTTPError` a 502. Starlette picks the most specific class along the
    exception's MRO, so a timeout is never a 502.
    """

    @app.exception_handler(httpx2.TimeoutException)
    async def timeout_handler(
        request: Request, exc: httpx2.TimeoutException
    ) -> JSONResponse:
        logger.error("outbound request failed", exc_info=exc)
        return problem(504)

    @app.exception_handler(httpx2.HTTPError)
    async def http_error_handler(
        request: Request, exc: httpx2.HTTPError
    ) -> JSONResponse:
        logger.error("outbound request failed", exc_info=exc)
        return problem(502)

    @app.exception_handler(FplGameUpdating)
    async def game_updating_handler(
        request: Request, exc: FplGameUpdating
    ) -> JSONResponse:
        return problem(503, "FPL_GAME_UPDATING")
