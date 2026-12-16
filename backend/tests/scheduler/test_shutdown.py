import asyncio
import threading
import time
from datetime import UTC, datetime, timedelta

import httpx2
import pytest
from fastapi.testclient import TestClient

from app.db import EngineDep
from app.http_client import HttpClientDep
from app.scheduler.jobs import register_jobs
from app.scheduler.lifespan import SchedulerDep
from app.settings import get_settings


def test_no_run_starts_once_shutdown_begins(app):
    starts: list[float] = []
    running = threading.Event()

    def busy() -> None:
        starts.append(time.monotonic())
        running.set()
        time.sleep(0.3)

    def register(scheduler: SchedulerDep) -> None:
        scheduler.add_job(busy, "interval", seconds=0.1, max_instances=3)

    app.dependency_overrides[register_jobs] = register
    with TestClient(app):
        assert running.wait(timeout=5)
        stopping = time.monotonic()
    # Runs that kept starting would do so until the limit, 15 s.
    assert all(start < stopping + 1 for start in starts)


def test_failed_and_missed_runs_do_not_delay_the_shutdown(app, logs):
    def fail() -> None:
        raise RuntimeError("job failed on purpose")

    def logged(text: str) -> bool:
        return any(text in record["event"] for record in logs())

    def register(scheduler: SchedulerDep) -> None:
        too_late = datetime.now(UTC) - timedelta(hours=1)
        scheduler.add_job(fail)
        scheduler.add_job(fail, "date", run_date=too_late)

    app.dependency_overrides[register_jobs] = register
    with TestClient(app):
        waited = time.monotonic() + 5
        while not (logged("raised an exception") and logged("was missed by")):
            assert time.monotonic() < waited
            time.sleep(0.02)
        stopping = time.monotonic()
    assert time.monotonic() - stopping < 5


def test_a_run_over_the_limit_is_cancelled_and_cleans_up_before_the_client_closes(
    app, settings, logs
):
    app.dependency_overrides[get_settings] = lambda: settings.model_copy(
        update={"shutdown_cleanup_timeout": 1}
    )
    started = threading.Event()
    client_closed: list[bool] = []

    def register(scheduler: SchedulerDep, client: HttpClientDep) -> None:
        async def block() -> None:
            started.set()
            try:
                await asyncio.sleep(60)
            finally:
                await asyncio.sleep(0.1)
                client_closed.append(client.is_closed)

        scheduler.add_job(block)

    app.dependency_overrides[register_jobs] = register
    with TestClient(app):
        assert started.wait(timeout=5)
        stopping = time.monotonic()
    assert 1 <= time.monotonic() - stopping < 5
    assert client_closed == [False]
    (error,) = [record for record in logs() if record["level"] == "error"]
    assert "CancelledError" in error["exception"]


def test_a_failed_startup_closes_what_it_opened(app):
    clients: list[httpx2.AsyncClient] = []
    engines = []

    def register(engine: EngineDep, client: HttpClientDep) -> None:
        engines.append((engine, engine.pool))
        clients.append(client)
        raise ValueError("no such job")

    app.dependency_overrides[register_jobs] = register
    with pytest.raises(ValueError, match="no such job"), TestClient(app):
        pass
    ((engine, pool),) = engines
    assert engine.pool is not pool
    assert clients[0].is_closed
