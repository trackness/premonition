---
paths:
  - "backend/**/*"
---

# Backend

- Request bodies that accept one of several shapes use a discriminated union, named with `type` (`type AnyLeakOverride = Annotated[Starts | Cameo | Out, Field(discriminator="kind")]`), so validation errors, the generated schema's included, point at the field and not at a union branch.
- Every route declares each error status it can answer with `error_responses(...)` from `app.problems`, except 500, which `create_app` declares for all of them.
- A handler that awaits nothing is a plain `def`. For the database it takes `ReadSessionDep` if it only reads, which neither waits for a writer nor blocks one and refuses writes, and `SessionDep` if it writes.
- A handler or job that awaits anything, such as an outbound request or an `asyncio.Lock`, is `async def`. The sessions are synchronous and would block the event loop, so it does each piece of database work through `run_in_threadpool` (FastAPI re-exports Starlette's), in its own short transaction from `SessionFactoryDep`. Never hold a transaction across an `await`.
- A handler owns the transaction of its `SessionDep`: `with session.begin():`. Code that opens its own session uses `with session_factory.begin() as session:`. Any other function given a session works in its caller's transaction.
- Use FastAPI `BackgroundTasks` only for short, best-effort work after a response.
- Each background task takes the `SessionFactoryDep` of its endpoint as an argument and opens its own session in a transaction with `session_factory.begin()`, which commits, rolls back on error and closes; never hand the request's session to a task.
- What is created once at startup and shared, such as a client or a pool, is a [lifespan dependency](https://fastapi.tiangolo.com/advanced/lifespan/) with its own `...Dep` alias; keep nothing on `app.state`. Close it in a `with` block or a `finally`, because a failed startup skips plain code after `yield`. Tests replace it through `app.dependency_overrides`, set before the `TestClient` context, and always use `TestClient` in a `with` block: without it every endpoint fails.
- Ask FPL and its login server through `FplClientDep`, which keeps to the rate limit, repeats a failed read and raises `FplGameUpdating` while the game is being updated. Make any other outbound call with the shared client from `HttpClientDep`. Never create a client per request.
- After changing ORM models, run `uv run alembic revision --autogenerate -m "<change>"` in `backend/`, review the revision, and run `task backend:migrations:check`, which fails on any model change no revision covers.
- `ON DELETE CASCADE` does nothing in a migration: a revision that deletes rows deletes the rows that refer to them too.
- A backend path family that a browser may navigate to, as `/api/` is, belongs in `RESERVED_PREFIXES` in `backend/app/frontend.py`, so unknown paths under it return the API's 404 instead of the SPA.
- The image writes only to `/data` and temporary files.

## Structure

- Code is organised by feature: a package `backend/app/<feature>/` holds one feature, whatever its URLs begin with, with those of `router.py`, `models.py` and service modules that it needs, as `backend/app/auth/` does. There is no flat `models.py` and no `routers/` folder.
- An endpoint's request and response models live in the `router.py` that uses them. One that several routers use lives in the module that builds it, as `CollectedOut` does in `backend/app/fpl/collected.py`.
- Every package under `backend/app/` has an `__init__.py`: none is a namespace package.
- `backend/app/domain/rules/` imports only the standard library.
- What the solver runs in its `spawn` process pool, `backend/app/solver/worker.py`, never imports FastAPI or SQLAlchemy, directly or through another module.
- Money is an integer number of tenths (`£10.5m` is `105`). Datetimes are timezone-aware UTC.
- Tests mirror the code they test: `backend/app/<path>/<module>.py` is tested in `backend/tests/<path>/test_<module>.py`. Checks of the whole project stay in `backend/tests/`. A test file is split only when its module is, except that a season's rules, `backend/app/domain/rules/season_2026_27.py`, have a test file for each kind of rule.
- `backend/tests/data/fpl/` holds FPL's recorded answers, with every field FPL sends, cut to three players a team, and answers made up from the fields that are known: `me`, `my-team` and the picks. A test reads them only with the `fpl` fixture in `backend/tests/conftest.py`, which replaces the clubs, players, leagues and entries of the recorded ones with made-up ones (`fpl("entry-90000001")`), and changes only the fields it is about. In `app`, `offline_fpl` stands in for FPL: it serves the recorded answers and what a test adds with `offline_fpl.answer(...)`.
- Tests use a `tmp_path` SQLite database and never touch `backend/data/app.db`. They call no host but this one, and a server they start listens on a free port (port 0), as `start_server` does, never on a fixed one.

## Telemetry

- `backend/app/telemetry.py` follows [FastAPI's documented setup](https://fastapi.tiangolo.com/advanced/opentelemetry/). The libraries read the `OTEL_*` variables: add no setting or exporter of our own.
- Log with structlog and keyword fields (`log.info("squad synced", entry_id=snapshot.entry_id)`); fields become OTLP attributes. Pass plain values, because OpenTelemetry logs a warning for a `UUID` or a `date`.
- Bind request-scoped fields with `structlog.contextvars.bind_contextvars`; every request starts with none.
- Never log credentials, tokens, cookies or form values. A new sensitive query parameter goes into both `SENSITIVE_QUERY_PARAMETERS` lists, in `backend/app/logging.py` and `frontend/src/telemetry/redact.ts`; a new sensitive log field or header goes into `SENSITIVE_FIELDS` in the first. Text inside a message is not redacted.

## Scheduled jobs

- Follow [Adding a job](../../README.md#adding-a-job) and [Stopping](../../README.md#stopping).
- A job is a function in the package of its feature, as `keep_signed_in` in `backend/app/auth/keep_alive.py` is. `register_jobs` in `backend/app/scheduler/jobs.py` adds it with the scheduler's own `add_job`. A job that awaits nothing is a plain `def`, which runs in a worker thread.
- Never create another scheduler or configure a persistent job store.
- Test jobs live in `backend/tests/scheduler/` and are added by a function that replaces `register_jobs` in `app.dependency_overrides`, set before the `TestClient` context. Never add a demonstration job, or any production hook that loads test jobs.
