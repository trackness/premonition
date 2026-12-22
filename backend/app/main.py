from fastapi import Depends, FastAPI

from app import health
from app.auth.router import router as auth_router
from app.auth.vault import get_vault
from app.automation.router import router as automation_router
from app.calibration.router import router as calibration_router
from app.dashboard.router import router as dashboard_router
from app.execution.router import router as execution_router
from app.fixtures.router import router as fixtures_router
from app.fpl.router import router as fpl_router
from app.frontend import add_frontend
from app.http_client import add_outbound_error_handlers
from app.leagues.router import router as leagues_router
from app.logging import configure_logging
from app.notifications.router import router as notifications_router
from app.problems import add_problem_details, error_responses
from app.project import PROJECT_NAME
from app.projections.router import router as projections_router
from app.runtime_config import get_frontend_telemetry_settings
from app.runtime_config import router as runtime_config_router
from app.scheduler.jobs import register_jobs
from app.scheduler.lifespan import run_scheduler
from app.settings import get_settings
from app.solver.router import router as solver_router
from app.sync.router import router as sync_router
from app.telemetry import add_telemetry, instrument_clients


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level)
    app = FastAPI(
        title=PROJECT_NAME,
        # Under the API's own prefix, which the dev proxy and the SPA's reserved paths already cover.
        openapi_url="/api/openapi.json",
        generate_unique_id_function=lambda route: route.name,
        responses=error_responses(500),
        dependencies=[
            # First, so that a bad value stops the start before any job runs.
            Depends(get_frontend_telemetry_settings, scope="lifespan"),
            Depends(instrument_clients, scope="lifespan"),
            Depends(get_vault, scope="lifespan"),
            # In this order, so that runs finish before what the jobs use closes.
            Depends(register_jobs, scope="lifespan"),
            Depends(run_scheduler, scope="lifespan"),
        ],
        telemetry={"auto_configure": True},
    )
    add_telemetry()
    add_problem_details(app)
    add_outbound_error_handlers(app)
    app.include_router(auth_router)
    app.include_router(automation_router)
    app.include_router(calibration_router)
    app.include_router(dashboard_router)
    app.include_router(execution_router)
    app.include_router(fixtures_router)
    app.include_router(fpl_router)
    app.include_router(leagues_router)
    app.include_router(health.router)
    app.include_router(notifications_router)
    app.include_router(projections_router)
    app.include_router(runtime_config_router)
    app.include_router(solver_router)
    app.include_router(sync_router)
    if settings.static_dir is not None:
        add_frontend(app, settings.static_dir)
    return app
