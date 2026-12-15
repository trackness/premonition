import threading
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from app.scheduler.jobs import register_jobs
from app.scheduler.lifespan import SchedulerDep


def test_the_registered_jobs_run_on_one_scheduler_that_stops_with_the_application(
    app, logs
):
    ran = threading.Event()
    schedulers = []

    def register(scheduler: SchedulerDep) -> None:
        schedulers.append(scheduler)
        scheduler.add_job(ran.set)

    app.dependency_overrides[register_jobs] = register
    with TestClient(app):
        assert ran.wait(timeout=5)
        (scheduler,) = schedulers
        assert scheduler.running
    assert not scheduler.running
    assert [r["event"] for r in logs()].count("scheduler started") == 1


def test_a_run_a_few_seconds_late_still_happens(app):
    ran = threading.Event()

    def register(scheduler: SchedulerDep) -> None:
        late = datetime.now(UTC) - timedelta(seconds=5)
        scheduler.add_job(ran.set, "date", run_date=late)

    app.dependency_overrides[register_jobs] = register
    with TestClient(app):
        assert ran.wait(timeout=5)
