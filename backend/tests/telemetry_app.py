"""The application with a few routes that exercise its telemetry."""

import contextlib
import logging
from typing import Annotated

import httpcore2
import httpx2
import structlog
from fastapi import APIRouter, FastAPI, Header, Response
from httpcore2._trace import Trace
from sqlalchemy import text

from app.db import ReadSessionDep, SessionDep
from app.http_client import HttpClientDep
from app.main import create_app

router = APIRouter(prefix="/api/test")
log = structlog.get_logger("app.example")


@router.get("/queries")
def queries(session: SessionDep, read_session: ReadSessionDep) -> None:
    session.execute(text("select 1"))
    read_session.execute(text("select 2"))


@router.get("/outbound")
async def outbound(client: HttpClientDep, url: Annotated[str, Header()]) -> None:
    await client.get(url)


@router.get("/send-credentials")
async def send_credentials(
    client: HttpClientDep, url: Annotated[str, Header()]
) -> None:
    await client.get(
        url,
        headers={
            "Authorization": "Bearer SENTINEL",
            "X-API-Authorization": "Bearer SENTINEL",
            "Cookie": "session=SENTINEL",
            "set_cookie": "session=SENTINEL",
            "access_token": "SENTINEL",
            "Refresh-Token": "SENTINEL",
            "id_token": "SENTINEL",
            "Cookie-Policy": "strict",
            "X-Has-Cookie": "yes",
            # For an operator's own setting to hide.
            "X-Session-Key": "operator-secret",
            "X-Debug-Dump": "operator-secret",
        },
    )


@router.get("/issue-credentials")
async def issue_credentials(response: Response) -> None:
    for name, value in (
        ("Set-Cookie", "session=SENTINEL"),
        ("Set-Cookie", "csrf=SENTINEL"),
        ("Authorization", "Bearer SENTINEL"),
        ("X_API_Authorization", "Bearer SENTINEL"),
        ("Cookie", "session=SENTINEL"),
        ("Access-Token", "SENTINEL"),
        ("refresh_token", "SENTINEL"),
        ("Id-Token", "SENTINEL"),
        ("Set-Cookie-Count", "2"),
        ("X-Has-Cookie", "yes"),
        ("X-Session-Key", "operator-secret"),
        ("X-Debug-Dump", "operator-secret"),
    ):
        response.headers.append(name, value)


@router.get("/debug-outbound")
async def debug_outbound(client: HttpClientDep, url: Annotated[str, Header()]) -> None:
    log.debug("application detail")
    logging.getLogger("library").debug("library detail")
    await client.get(url)
    # A header that h11 refuses, such as a token with a line break: its error quotes the value.
    with contextlib.suppress(httpx2.LocalProtocolError):
        await client.get(url, headers={"Authorization": "Bearer SENTINEL\n"})
    # The two records below are traced here as httpcore2 does. HTTP/2 needs `h2`, which is not installed.
    # A proxy works, but its record comes from a tunnel to an `https` URL, and the tests run no TLS server or proxy.
    request = httpcore2.Request("GET", url)
    async with Trace(
        "receive_response_headers",
        logging.getLogger("httpcore2.http2"),
        request,
        {"request": request, "stream_id": 1},
    ) as trace:
        trace.return_value = (
            200,
            [
                (b"set-cookie", b"session=SENTINEL"),
                (b"x-session-key", b"operator-secret"),
            ],
        )
    async with Trace(
        "start_tls",
        logging.getLogger("httpcore2.proxy"),
        request,
        {"server_hostname": "proxied.test", "timeout": 5.0},
    ):
        pass


@router.get("/log-credentials")
async def log_credentials() -> None:
    structlog.contextvars.bind_contextvars(set_cookie="session=SENTINEL")
    fields = {
        "authorization": "Bearer SENTINEL",
        "COOKIE": "session=SENTINEL",
        "x_api_authorization": "Bearer SENTINEL",
        "headers": httpx2.Headers(
            [
                ("Set-Cookie", "session=SENTINEL"),
                ("Set-Cookie", "csrf=SENTINEL"),
                ("X-API-Authorization", "Bearer SENTINEL"),
                ("Content-Type", "application/json"),
            ]
        ),
        "responses": [
            {
                "body": {
                    "access_token": {"value": "SENTINEL"},
                    "Refresh-Token": "SENTINEL",
                    "id_token": "SENTINEL",
                    "access_token_expires_in": 28800,
                    "detail": "no authorization header",
                }
            }
        ],
        # Headers as name and value pairs, as httpx2 and ASGI list them.
        "pairs": [("Authorization", "Bearer SENTINEL"), ("Accept", "text/html")],
        "raw": [(b"cookie", b"session=SENTINEL"), (b"host", b"app.test")],
    }
    log.bind(Id_Token="SENTINEL").info("token refused", **fields)
    logging.getLogger("library").info("token refused", extra=fields)


@router.get("/log-byte-names")
async def log_byte_names() -> None:
    fields = {
        "entry_id": 3,
        # Headers as `dict` makes them from ASGI's list, with names and values of bytes.
        "headers": {
            b"host": b"app.test",
            b"cookie": b"session=SENTINEL",
            b"authorization": b"Bearer SENTINEL",
        },
        "responses": [
            {
                b"Set-Cookie": b"session=SENTINEL",
                b"X-API-Authorization": b"Bearer SENTINEL",
            }
        ],
    }
    log.info("headers read", **fields)
    logging.getLogger("library").info("headers read", extra=fields)


@router.get("/log-items-views")
async def log_items_views() -> None:
    fields = {
        # As `response.headers.items()` of the shared client gives them.
        "headers": httpx2.Headers(
            [
                ("Authorization", "Bearer SENTINEL"),
                ("Set-Cookie", "session=SENTINEL"),
                ("Set-Cookie", "csrf=SENTINEL"),
                ("Content-Type", "application/json"),
            ]
        ).items(),
        # A view that is not a `dict`'s, deeper down.
        "responses": [
            {
                "cookies": httpx2.Cookies(
                    {"access_token": "SENTINEL", "theme": "dark"}
                ).items()
            }
        ],
        # A credential inside a value of a view.
        "replies": {
            "login": {"refresh_token": "SENTINEL", "expires_in": 28800}
        }.items(),
    }
    log.info("items listed", **fields)
    logging.getLogger("library").info("items listed", extra=fields)


@router.get("/log-bound-items-view")
async def log_bound_items_view() -> None:
    structlog.contextvars.bind_contextvars(
        headers=httpx2.Headers(
            {"Authorization": "Bearer SENTINEL", "Content-Type": "application/json"}
        ).items()
    )
    log.info("headers noted")
    logging.getLogger("library").info("headers bound")
    raise ValueError("refused")


@router.get("/log-mapping-event")
async def log_mapping_event() -> None:
    log.info(
        {
            "probe": "event mapping",
            "access_token": "SENTINEL",
            "responses": [{"Set-Cookie": "session=SENTINEL", "status": 200}],
        }
    )


@router.get("/log-messages")
async def log_messages() -> None:
    library = logging.getLogger("library")
    extra = {"probe": "message"}
    library.info("%s=%s", "cookie", "ginger", extra=extra)
    library.info("%(cookie)s", {"cookie": "oatmeal"}, extra=extra)


@router.get("/log")
async def write_log() -> None:
    structlog.contextvars.bind_contextvars(tenant="t1")
    log.info("squad synced", entry_id=3, entry_name="Premonition XI")


@router.get("/plain")
async def write_plain_log() -> None:
    log.info("plain")
    logging.getLogger("library").info({"state": "ready"})


@router.get("/error")
async def error() -> None:
    structlog.contextvars.bind_contextvars(tenant="t1")
    raise ValueError("boom")


def create_app_with_routes() -> FastAPI:
    app = create_app()
    app.include_router(router)
    return app
