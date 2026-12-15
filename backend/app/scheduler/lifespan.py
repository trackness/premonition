import asyncio
from collections.abc import AsyncGenerator
from contextlib import suppress
from typing import Annotated

import structlog
from apscheduler.events import (
    EVENT_JOB_ERROR,
    EVENT_JOB_EXECUTED,
    EVENT_JOB_MISSED,
    EVENT_JOB_SUBMITTED,
    JobExecutionEvent,
    JobSubmissionEvent,
)
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import Depends

from app.settings import SettingsDep

logger = structlog.get_logger(__name__)


def get_scheduler() -> AsyncIOScheduler:
    return AsyncIOScheduler(timezone="UTC", job_defaults={"misfire_grace_time": 60})


SchedulerDep = Annotated[AsyncIOScheduler, Depends(get_scheduler, scope="lifespan")]


async def run_scheduler(
    scheduler: SchedulerDep, settings: SettingsDep
) -> AsyncGenerator[None]:
    runs = 0

    def count_runs(event: JobSubmissionEvent | JobExecutionEvent) -> None:
        nonlocal runs
        if isinstance(event, JobSubmissionEvent):
            runs += len(event.scheduled_run_times)
        else:
            runs -= 1

    async def wait_for_runs(timeout: float) -> None:
        with suppress(TimeoutError):
            async with asyncio.timeout(timeout):
                while runs:
                    await asyncio.sleep(0.05)

    scheduler.add_listener(
        count_runs,
        EVENT_JOB_SUBMITTED | EVENT_JOB_EXECUTED | EVENT_JOB_ERROR | EVENT_JOB_MISSED,
    )
    scheduler.start()
    logger.info("scheduler started")
    try:
        yield
    finally:
        # AsyncIOScheduler.shutdown() cancels the runs in progress, even with wait=True.
        scheduler.pause()
        await wait_for_runs(settings.shutdown_cleanup_timeout)
        scheduler.shutdown()
        # Time for cancelled runs to clean up and log, while what they use is still open.
        await wait_for_runs(1)
