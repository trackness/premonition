"""The application with a few routes that exercise its telemetry."""

import logging
from typing import Annotated

import structlog
from fastapi import APIRouter, FastAPI, Header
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
