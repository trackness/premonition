from app.scheduler.lifespan import SchedulerDep


def register_jobs(scheduler: SchedulerDep) -> None:
    """Add the application's jobs here with `scheduler.add_job`; this runs at every startup.

    Declare what the jobs use as further parameters, such as `SessionFactoryDep` and `HttpClientDep`.
    """
