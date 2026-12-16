---
paths:
  - "backend/**/*"
---

# Backend

- Request bodies that accept one of several shapes use a discriminated union, named with `type` (`type AnyLeakOverride = Annotated[Starts | Cameo | Out, Field(discriminator="kind")]`), so validation errors, the generated schema's included, point at the field and not at a union branch.
- Every route declares its error statuses with `error_responses(...)` from `app.problems`.
- Database-backed endpoints are plain `def` handlers that take `SessionDep`.
- The handler or service that writes owns the transaction with `with session.begin():`.
- A pure-read endpoint may take `ReadSessionDep` instead: it reads without waiting for or blocking a writer, and refuses writes.
- Use FastAPI `BackgroundTasks` only for short, best-effort work after a response.
- Each background task takes the `SessionFactoryDep` of its endpoint as an argument and opens its own session in a transaction with `session_factory.begin()`, which commits, rolls back on error and closes; never hand the request's session to a task.
- What is created once at startup and shared, such as a client or a pool, is a [lifespan dependency](https://fastapi.tiangolo.com/advanced/lifespan/) with its own `...Dep` alias; keep nothing on `app.state`. Close it in a `with` block or a `finally`, because a failed startup skips plain code after `yield`. Tests replace it through `app.dependency_overrides`, set before the `TestClient` context, and always use `TestClient` in a `with` block: without it every endpoint fails.
- Make outbound HTTP calls with the shared client from `HttpClientDep`, and never create a client per request.
- After changing ORM models, run `uv run alembic revision --autogenerate -m "<change>"` in `backend/`, review the revision, and run `task check`; its `backend:migrations:check` fails on any model change no revision covers.
- `ON DELETE CASCADE` does nothing in a migration: a revision that deletes rows deletes the rows that refer to them too.
- A backend path family that a browser may navigate to, as `/api/` is, belongs in `RESERVED_PREFIXES` in `backend/app/frontend.py`, so unknown paths under it return the API's 404 instead of the SPA.
- The image writes only to `/data` and temporary files.

## Telemetry

- `backend/app/telemetry.py` follows [FastAPI's documented setup](https://fastapi.tiangolo.com/advanced/opentelemetry/). The libraries read the `OTEL_*` variables: add no setting or exporter of our own.
- Log with structlog and keyword fields (`log.info("squad synced", entry_id=snapshot.entry_id)`); fields become OTLP attributes. Pass plain values, because OpenTelemetry logs a warning for a `UUID` or a `date`.
- Bind request-scoped fields with `structlog.contextvars.bind_contextvars`; every request starts with none.
- Never log credentials, tokens, cookies or form values. A new sensitive query parameter goes into both `SENSITIVE_QUERY_PARAMETERS` lists, in `backend/app/logging.py` and `frontend/src/telemetry/redact.ts`.

## Scheduled jobs

- Follow [Adding a job](../../README.md#adding-a-job) and [Stopping](../../README.md#stopping).
- Add jobs with the scheduler's own `add_job`, in `register_jobs` in `backend/app/scheduler/jobs.py`. Database work goes in a plain `def` job, because the sessions are synchronous and would block the event loop; outbound requests go in an `async def` job.
- Never create another scheduler or configure a persistent job store.
- Test jobs live in `backend/tests/scheduler/` and are added by a function that replaces `register_jobs` in `app.dependency_overrides`, set before the `TestClient` context. Never add a demonstration job, or any production hook that loads test jobs.
