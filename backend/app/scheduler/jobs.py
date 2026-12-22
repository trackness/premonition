from collections.abc import Callable
from datetime import datetime
from typing import Annotated

from fastapi import Depends

from app.auth.keep_alive import RefreshLockDep, keep_signed_in
from app.auth.vault import VaultDep
from app.db import SessionFactoryDep
from app.fpl.client import FplClientDep
from app.fpl.freshness import current_time
from app.scheduler.lifespan import SchedulerDep
from app.sync.runner import collect_due


def get_clock() -> Callable[[], datetime]:
    """What tells a job the time of its run: it returns a function that gives it."""
    return current_time


ClockDep = Annotated[Callable[[], datetime], Depends(get_clock, scope="lifespan")]


def register_jobs(
    scheduler: SchedulerDep,
    fpl: FplClientDep,
    session_factory: SessionFactoryDep,
    clock: ClockDep,
    vault: VaultDep,
    lock: RefreshLockDep,
) -> None:
    """Add the application's jobs here with `scheduler.add_job`; this runs at every startup.

    Declare what the jobs use as further parameters, such as `SessionFactoryDep` and `HttpClientDep`.
    """
    scheduler.add_job(
        collect_due,
        "interval",
        minutes=1,
        kwargs={"fpl": fpl, "session_factory": session_factory, "clock": clock},
    )
    scheduler.add_job(
        keep_signed_in,
        "interval",
        minutes=5,
        kwargs={
            "fpl": fpl,
            "session_factory": session_factory,
            "vault": vault,
            "lock": lock,
            "clock": clock,
        },
    )
