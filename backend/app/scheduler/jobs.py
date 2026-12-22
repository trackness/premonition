from app.auth.keep_alive import RefreshLockDep, keep_signed_in
from app.auth.vault import VaultDep
from app.db import SessionFactoryDep
from app.domain.rules.season_2026_27 import FINALIZATION_TIME, FINALIZATION_ZONE
from app.fpl.client import FplClientDep
from app.fpl.freshness import ClockDep, get_clock
from app.scheduler.lifespan import SchedulerDep
from app.sync.runner import SyncContextDep, collect_after_lockdown, collect_due

# The clock of the jobs is replaced through `get_clock`, so it is offered here too.
__all__ = ["get_clock", "register_jobs"]


def register_jobs(
    scheduler: SchedulerDep,
    fpl: FplClientDep,
    session_factory: SessionFactoryDep,
    clock: ClockDep,
    vault: VaultDep,
    lock: RefreshLockDep,
    sync: SyncContextDep,
) -> None:
    """Add the application's jobs here with `scheduler.add_job`; this runs at every startup.

    Declare what the jobs use as further parameters, such as `SessionFactoryDep` and `HttpClientDep`.
    """
    scheduler.add_job(collect_due, "interval", minutes=1, args=[sync])
    scheduler.add_job(
        collect_after_lockdown,
        "cron",
        hour=FINALIZATION_TIME.hour,
        minute=1,
        timezone=FINALIZATION_ZONE,
        args=[sync],
    )
    scheduler.add_job(
        keep_signed_in,
        "interval",
        minutes=5,
        kwargs={
            "fpl": fpl,
            "session_factory": session_factory,
            "clock": clock,
            "vault": vault,
            "lock": lock,
        },
    )
