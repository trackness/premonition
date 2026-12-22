# premonition

Built on the [trackness/spa-react-python](https://github.com/trackness/spa-react-python) template.

## Prerequisites

- git.
- [Task](https://taskfile.dev/docs/installation/) 3.47 or later, the entry point for every command in this application.
- [uv](https://docs.astral.sh/uv/), which downloads CPython 3.15 when it is missing.
- [pnpm](https://pnpm.io/installation), at least the version in `frontend/package.json` under `devEngines.packageManager`.
- [gh](https://cli.github.com), for `task check`, which installs the `github/gh-actions-lock` extension when it is missing.
- Docker with Docker Compose 2.24.0 or later (see [Running it](#running-it)), for `task image:build` and `task image:check`.

Node.js needs no separate install: pnpm installs the version `devEngines.runtime` declares into the project.

## Getting started

- `task setup` installs the backend and frontend dependencies and the Chromium build the browser tests use, and migrates the local SQLite database, without starting servers.
- On Linux, Chromium also needs system libraries: run `pnpm --dir frontend exec playwright install-deps chromium` once (it asks for `sudo`).
- pnpm asks before a dependency may run build scripts or provide agent skills. The answers are in `frontend/pnpm-workspace.yaml`. When pnpm reports packages awaiting approval, answer with `pnpm approve` in `frontend/` and commit the file. The same file's `trustPolicy` refuses a release with weaker proof of origin than the package's earlier ones, and its `overrides` replace two vulnerable versions that Hey API pins.
- `task dev` runs setup first, then starts Uvicorn with reload and Vite with hot module replacement, and prints the URL to open, `http://localhost:5173` by default.
- Ports: `FRONTEND_PORT` changes Vite's port, and Vite stops rather than pick another if it is taken. Vite proxies `/api/`, `/healthz` and `/runtime-config.js` to the backend's `UVICORN_PORT`, so the browser always uses origin-relative URLs. To run the backend on another port, set it in the environment (`UVICORN_PORT=8001 task dev`) or in `backend/.env`.
- Stopping: Ctrl-C stops both servers, after in-flight requests drain and application cleanup runs within the [shutdown budget](#shutdown-budget). A second Ctrl-C while requests drain stops waiting for them and skips that cleanup; a cleanup that has started runs to its limit.
- Dark theme: shadcn's dark colours are in the stylesheet, but nothing switches them on: [shadcn's dark mode guide](https://ui.shadcn.com/docs/dark-mode/vite#create-a-theme-provider) shows how to add the switch.

## Checks

- `task check` runs every check that needs no Docker. `task --list` describes every task, and any check can run on its own, for example `task frontend:test`.
- zizmor audits the workflows offline in `task check`, and online in a CI step of its own. To run the online audits locally: `GH_TOKEN=$(gh auth token) task check:workflows`.
- Browser tests run headless. The contract tests start their own backend on a free port, against a temporary database.
- `task frontend:e2e` runs Playwright's development tests against `task dev`, which it starts unless it is already running, or against the instance that `BASE_URL` names.
- `task image:check` builds the production image (`task image:build`) and runs the packaged checks against it through `compose.yaml`:
  - the Playwright `packaged` project: UI and API together, and a nested-route direct link;
  - the pytest `packaged` suite: non-root user, one process whatever `WEB_CONCURRENCY` says, stop within the budget, backup and restore, no server after a failed migration.

  It publishes the application on a free port, and removes its containers and volume afterwards. `CHECK_IMAGE=<image> task image:check` checks an existing image instead of building one.

## API client

`frontend/src/client/` and `frontend/openapi.json` are generated and committed. After any change to the backend's routes or models, `task api:generate` exports the schema from the code, without a running server, and regenerates the client; commit both with the API change. `task check:api` fails when they are stale.

## Configuration

The backend reads its settings from environment variables when it starts. In development they can also go in `backend/.env`; a variable set in the environment wins over the file. `task dev` loads the file. If you start `uvicorn` by hand, the application still loads it, but too late for [Uvicorn's own settings](https://uvicorn.dev/settings/), the `UVICORN_*` variables and `FORWARDED_ALLOW_IPS`.

An invalid value in this table stops startup with an error, except in `FORWARDED_ALLOW_IPS`, which is not checked. So does an empty one, except in Uvicorn's settings: an empty `UVICORN_*` variable counts as unset, and for `FORWARDED_ALLOW_IPS` see [Reverse proxy](#reverse-proxy). In the container an empty `UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN` means no limit, so a request that hangs keeps it running until Docker kills it. Compose refuses a `UVICORN_PORT` above 65535, but the server does not: started with `docker run`, it runs and cannot be reached.

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_PATH` | `data/app.db` | The SQLite file, relative to the working directory, which is `backend/` for every task; its directory is created if missing. |
| `UVICORN_HOST` | `127.0.0.1` | The address the server listens on. The image always listens on `0.0.0.0`. |
| `UVICORN_PORT` | `8000` | The port the server listens on. |
| `LOG_LEVEL` | `INFO` | The log level, applied to every logger, except the reloader's own lines in development, and `httpcore2.http11` and `httpcore2.http2`, which stay at `INFO` because their debug records hold headers as text, credentials included. |
| `UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN` | `10` | Seconds to wait for in-flight requests after a stop signal; see [Shutdown budget](#shutdown-budget). |
| `SHUTDOWN_CLEANUP_TIMEOUT` | `15` | Seconds that scheduled jobs get to finish after in-flight requests drain; see [Shutdown budget](#shutdown-budget). |
| `FORWARDED_ALLOW_IPS` | see [Reverse proxy](#reverse-proxy) | The proxies whose forwarded headers are trusted. |
| `STATIC_DIR` | unset | The directory of the built SPA that FastAPI serves at every path the API does not claim. It stays unset in development, where Vite serves the SPA. |
| `PREMONITION_MASTER_KEY` | unset | The keys that encrypt stored credentials: comma-separated, newest first, each at least 32 characters. Unset, the application starts without the vault and cannot store credentials. To change keys, put the new key first and keep the old one after it until the application has started once. Generate one with `python -c "import secrets; print(secrets.token_urlsafe(32))"`. |

Each feature keeps its own prefixed settings, described in its own section. An empty `OTEL_*` or `FRONTEND_OTEL_*` variable counts as unset, but empty `OTEL_EXPORTER_OTLP_TIMEOUT` and `OTEL_SEMCONV_STABILITY_OPT_IN` mean OpenTelemetry's default, not this application's.

The production image sets `DATABASE_PATH=/data/app.db`, `STATIC_DIR=/app/static` and `UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN=10`. In a deployment, settings go in a `.env` file beside `compose.yaml`, one `NAME=value` per line, and `docker compose up -d` applies them by recreating the container. `UVICORN_PORT` also moves the port the application listens on inside the container, and `compose.yaml` publishes it on host port `HOST_PORT`, 8000 unless set.

A change takes effect only when the server starts, so restart `task dev` or recreate the container (`docker compose up -d`). Hot reload restarts application code, not server configuration.

### Shutdown budget

On a stop signal the server stops accepting requests and waits up to `UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN` seconds for in-flight requests, then gives scheduled jobs up to `SHUTDOWN_CLEANUP_TIMEOUT` seconds to finish. The budget is their sum, 25 seconds by default; work still running when it is spent may be interrupted. On top of the budget, a job cancelled at its end gets up to one second to clean up, and telemetry not yet exported is sent last.

`compose.yaml` sets `stop_grace_period: 30s`, which leaves five seconds after the default budget for these last two steps. Docker kills anything still running after 30 seconds. If you raise either timeout, raise `stop_grace_period` by as much.

A stop during startup ends the container at once, and an interrupted migration is rolled back and runs again at the next start. A container stopped by the signal exits with status 143, and one that Docker had to kill with 137.

## Reverse proxy

Behind a reverse proxy, Uvicorn takes the client address and scheme from `X-Forwarded-For` and `X-Forwarded-Proto`, but only from sources listed in `FORWARDED_ALLOW_IPS`. Uvicorn's default trusts loopback only (`127.0.0.1`, `::1`). A proxy that reaches the application from any other address, which includes one in another container and usually one on the Docker host, is ignored until you name it: set `FORWARDED_ALLOW_IPS` in the deployment's `.env` to the address the application sees the proxy connect from, or to its network. For a proxy in another container that is the container's address on the network they share; for one on the Docker host it is the gateway of the application's Compose network, not `127.0.0.1`. Until you name it, that address is the client in the access lines of `docker compose logs app`. Docker assigns the subnet, so yours can differ from this example: `FORWARDED_ALLOW_IPS=172.18.0.0/16`.

Any caller in an allowed network can supply forwarded information, and so claim any client address or scheme. Name the proxy's own address where other hosts share its network.

The value replaces the whole default: a comma-separated list of addresses and CIDR ranges trusts only those, `*` trusts every source, and an empty value (`FORWARDED_ALLOW_IPS=`) trusts none.

## Error responses

Every API error is an [RFC 9457](https://www.rfc-editor.org/rfc/rfc9457.html) Problem Details object served as `application/problem+json`: `type` (always `about:blank`), `title` (the HTTP status phrase, or for a code with no registered phrase its RFC 9110 class name, such as `Client Error` for 499), `status`, and `detail` when there is something safe to say. An unexpected failure returns 500 with no detail, and its traceback goes to the backend log.

Request validation failures return 422 with the detail `Request validation failed.` and an `errors` extension member, which the OpenAPI schema documents as `ValidationProblem`. Each entry names one invalid input: `location` (`body`, `query`, `path`, `header` or `cookie`), `pointer` (an [RFC 6901](https://www.rfc-editor.org/rfc/rfc6901.html) JSON Pointer within that location, such as `#/transfers/0/selling_price`; `#` for a body that is not valid JSON) and `detail` (the validation message). For example, `GET /api/projections?gameweek=39`, whose `gameweek` query parameter is limited to 1 to 38, gets:

```json
{
  "type": "about:blank",
  "title": "Unprocessable Content",
  "status": 422,
  "detail": "Request validation failed.",
  "errors": [
    {
      "detail": "Input should be less than or equal to 38",
      "pointer": "#/gameweek",
      "location": "query"
    }
  ]
}
```

An outbound call that fails, and that the application lets propagate, returns 504 (Gateway Timeout) when it timed out and 502 (Bad Gateway) otherwise, with no upstream details in the body. The exception is a 503 or an HTML page from FPL, which means that it is updating the game: the request is not sent again, and the failure, when the application lets it propagate, returns 503 (Service Unavailable) with the detail `FPL_GAME_UPDATING`.

## Deployment

The application ships as one image, `ghcr.io/trackness/premonition:latest`, run by one Compose service, `app`, on one Docker host. Reverse proxies and telemetry destinations stay outside the deployment and are reached through settings.

On the published port, FastAPI answers the API under `/api/`, whose OpenAPI schema is `/api/openapi.json`, with a 404 for unknown paths there. It also answers `/healthz`, `/runtime-config.js`, and `/docs`, `/docs/oauth2-redirect` and `/redoc`, its interactive API documentation. Every other path goes to the SPA.

### Running it

Copy this repository's `compose.yaml` into an empty directory on the Docker host, optionally create `.env` beside it (see Configuration), then run `docker compose up -d` in that directory. Compose pulls the image and creates the named volume for the database. No source checkout or build is needed. If the package is private, [sign the host in to ghcr.io](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry#authenticating-to-the-container-registry) with `docker login ghcr.io` first. The host needs Docker Compose 2.24.0 or later, for the optional `.env` entry in `compose.yaml`.

The host port, `HOST_PORT`, is published on every host interface, so other machines reach `http://<docker-host>:<HOST_PORT>`. Docker diverts its traffic before it reaches `ufw`, so `ufw` rules do not block it. To keep the application local, for example behind a reverse proxy on the same host, change the mapping in `compose.yaml` to `"127.0.0.1:${HOST_PORT:-8000}:${UVICORN_PORT:-8000}"`.

### Startup and health

Every start runs `alembic upgrade head` before the server begins serving. If a migration fails, the container logs the error and exits without starting the server, and Docker keeps restarting it until the cause is fixed. `docker compose logs app` shows the error.

`docker compose ps` shows `health: starting` until `/healthz` first answers, then `healthy`, which means migrations completed and FastAPI is serving. It shows `unhealthy` after three failed checks in a row.

### Updating

Note the digest of the image you run, which `docker image inspect --format '{{index .RepoDigests 0}}' ghcr.io/trackness/premonition:latest` prints as `ghcr.io/trackness/premonition@sha256:<digest>`. Run `docker compose pull`, then back up the database (see Backup and restore), because a new image may migrate it in place, then run `docker compose up -d`. It stops the running container within the [shutdown budget](#shutdown-budget) before the new one starts, migrates and serves. `docker compose up -d` alone keeps a `latest` image already on the host.

Every published image stays in the package under its digest after `latest` moves on. To go back to the image you noted, set `image:` in `compose.yaml` to it and run `docker compose up -d`. If the newer image migrated the database, the older one fails its startup migration, so restore the backup you took before the update (see Backup and restore). While `image:` names a digest, `docker compose pull` keeps that image; set it back to `:latest` to update again.

### Data

The database is `/data/app.db` on the named volume `data`. `docker compose down` keeps the volume; `docker compose down --volumes` deletes it. Compose prefixes the volume's name with the deployment directory's name, so after a rename of that directory the application starts with a new, empty volume. The old one remains, and returns with the old name. To rename for good, back up before and restore after.

SQLite runs in write-ahead-log mode with `synchronous=NORMAL`: the database stays consistent and committed transactions survive a crash of the application, but a committed transaction [might roll back following a power loss or system crash](https://www.sqlite.org/pragma.html#pragma_synchronous).

Run without Compose and without a mount at `/data`, the image keeps the database in an anonymous volume. Removing the container leaves that volume behind (`docker run --rm` and `docker rm --volumes` delete it), but a new container gets a new, empty one, so name a volume to keep the data: `docker run -v <name>:/data …`.

To keep the database in a host directory instead, replace `- data:/data` with `- ./data:/data` in `compose.yaml` and prepare the directory. The application runs as UID 10001 and GID 10001 and must own it. Run each command on its own:

- `mkdir data`
- `chmod 0750 data`
- `sudo chown 10001:10001 data`

### Backup and restore

To back up, run this in the deployment directory while the service runs:

- `docker compose exec -T app python -m app.backup > app-backup.db`

It writes a consistent, integrity-checked snapshot of the live database, using SQLite's online backup API, to the file you name, outside the data volume. `-T` keeps the output binary-clean, and log lines go to standard error. A non-zero exit status means the file is not a backup. The shell empties the named file before the command starts, so a failed run destroys whatever backup was already under that name: write each backup to a new file name, and keep the previous one until the new one succeeds. No source checkout is needed.

Each deployment schedules its own backups, for example with cron on the host. The application schedules none.

To restore, run each command in the deployment directory, in order. Step 1 deletes the data volume and with it the current database. First save the current database to a different file than the snapshot you are restoring. This command works whether or not the service is running:

- `docker compose run --rm --no-deps -T app python -m app.backup > app-before-restore.db`

In step 2, `app-backup.db` stands for the snapshot you are restoring.

If you keep the database in a host directory instead of the named volume (see Data), step 1 deletes nothing. Before step 2, move the old directory away with `sudo mv data data-before-restore`, and prepare a new `data` directory as described under Data.

| Step | Command | What it does |
|---|---|---|
| 1 | `docker compose down --volumes` | Stops the container and deletes the data volume. |
| 2 | `docker compose run --rm --no-deps -T app python -m app.restore < app-backup.db` | Creates a fresh, correctly owned volume, loads the snapshot into it and publishes no ports. |
| 3 | `docker compose up -d` | Starts the service. If step 2 failed, do not run this step: starting the service would create a new empty database, and restore would then refuse. Fix the cause and run step 2 again. |
| 4 | Wait until `docker compose ps` shows `healthy`, then open `http://<docker-host>:<HOST_PORT>/` | Confirms the recovered data. |

`restore` refuses to overwrite an existing database and rejects input that is empty or not an intact SQLite database. In each case it exits with status 1 and leaves nothing behind. A restored database must be started with the same `PREMONITION_MASTER_KEY` it was backed up under; otherwise `GET /api/auth/status` reports `KEY_MISMATCH` and stored credentials stay unreadable until the right key is set.

### Behind a reverse proxy

Point your reverse proxy at `http://<docker-host>:<HOST_PORT>`. You supply the host, domain, DNS and HTTPS. Set `FORWARDED_ALLOW_IPS` as [Reverse proxy](#reverse-proxy) describes, or redirects use `http` and logs show the proxy as the client. With the loopback mapping from [Running it](#running-it), a proxy on the same host uses `http://127.0.0.1:<HOST_PORT>`.

## Publishing

Each push to `main`, a merge included, runs `.github/workflows/release.yml`. It builds the image from the head of `main` for `linux/amd64`, runs `task image:check` against it, and only then pushes it as `ghcr.io/trackness/premonition:latest`, replacing the previous `latest`. No other tag, version or GitHub Release is published, and pull requests publish nothing. To start it by hand, for example after the `auto-merge` job merged an update but could not start it, choose the `release` workflow in the repository's Actions tab and **Run workflow** on `main`.

The project is checked and published for one platform, Linux on amd64. An image you build on your own machine, with `task image:build` or `task image:check`, is built for that machine instead, and the published image runs on an Apple-silicon Mac under emulation.

The image carries BuildKit provenance (`mode=max`) and an SPDX SBOM of its runtime image, which these commands print:

- `docker buildx imagetools inspect ghcr.io/trackness/premonition:latest --format '{{json .Provenance}}'`
- `docker buildx imagetools inspect ghcr.io/trackness/premonition:latest --format '{{json .SBOM}}'`

Releases run one at a time. When several merges land close together, GitHub cancels the waiting runs that a newer one replaces, and the last run publishes them all. Re-running an old release publishes the head of `main`, not the old commit; to go back to an older image, see [Updating](#updating).

The workflow authenticates with `GITHUB_TOKEN` and the `packages: write` permission, and publishing from the workflow links the package to the repository.

Package visibility is a one-time setting. Public Container registry packages can be pulled without signing in; a private one needs the login in [Running it](#running-it). An admin of the package makes it public in the package's settings: Package settings → Danger Zone → Change visibility → Public. GitHub's documentation disagrees on whether a package published from a workflow starts with the repository's visibility, so check the package's visibility after the first release.

## Telemetry

The backend uses [FastAPI's own OpenTelemetry support](https://fastapi.tiangolo.com/advanced/opentelemetry/), and `backend/app/telemetry.py` adds database queries, outbound requests and logs to it. It needs no configuration: until a variable names a destination, nothing is sent anywhere, and the log goes to stdout.

To export traces, metrics and logs, point the application at an OpenTelemetry Collector or any backend that accepts OTLP over HTTP:

```
OTEL_EXPORTER_OTLP_ENDPOINT=https://collector.example.com:4318
OTEL_EXPORTER_OTLP_HEADERS=authorization=Bearer%20<token>
```

These are OpenTelemetry's standard variables, read by its libraries: see its [exporter](https://opentelemetry.io/docs/languages/sdk-configuration/otlp-exporter/) and [general](https://opentelemetry.io/docs/languages/sdk-configuration/general/) settings for the rest. The ones most often needed, with this application's defaults:

| Variable | Default | Purpose |
|---|---|---|
| `OTEL_EXPORTER_OTLP_ENDPOINT` | unset | The base URL for every signal; `/v1/traces`, `/v1/metrics` and `/v1/logs` are appended. `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`, and the same for `METRICS` and `LOGS`, is the full URL for one signal. |
| `OTEL_TRACES_EXPORTER`, `OTEL_METRICS_EXPORTER`, `OTEL_LOGS_EXPORTER` | `otlp` | `none` stops the export of that signal. |
| `OTEL_SERVICE_NAME` | `premonition` | The backend's service name; the browser's is the same with `-web` added, so a trace shows which side each span ran on. A `service.name` in `OTEL_RESOURCE_ATTRIBUTES` works too. |
| `OTEL_EXPORTER_OTLP_TIMEOUT` | `3` | Seconds one export may take. A Collector that is down, or accepts connections and never answers, delays a stop by several times this. If that outlasts `stop_grace_period`, Docker kills the container, and only unsent telemetry is lost. |
| `OTEL_SEMCONV_STABILITY_OPT_IN` | `http,database` | Gives spans OpenTelemetry's current attribute names, such as `db.query.text`. |

With `OTEL_EXPORTER_OTLP_ENDPOINT` set, any value but `otlp` or `none` in an `_EXPORTER` variable, such as `OTEL_METRICS_EXPORTER=prometheus`, stops the export of every signal. So does a protocol other than `http/protobuf`, or an endpoint without `http://` or `https://`. The application starts all the same and logs `FastAPI automatic telemetry configuration failed` with the reason.

To verify, request `/healthz`, copy `otelTraceID` from its line in `docker compose logs app`, and search for that trace in your backend.

### Metrics

Metrics, such as request durations and database connections, are pushed over OTLP every 60 seconds; `OTEL_METRIC_EXPORT_INTERVAL` changes that, in milliseconds. The application serves no metrics endpoint to scrape.

Prometheus accepts them when it is started with [`--web.enable-otlp-receiver`](https://prometheus.io/docs/guides/opentelemetry/). Point the metrics, and only those, at it:

```
OTEL_EXPORTER_OTLP_METRICS_ENDPOINT=http://<prometheus>:9090/api/v1/otlp/v1/metrics
```

If Prometheus runs in another Compose project on the same host, put both on one Docker network, so that its name resolves.

The receiver needs no login, so keep it on a private network that the application can reach.

For a Prometheus you cannot change, send the metrics to an OpenTelemetry Collector instead, and let Prometheus scrape the Collector's [`prometheus` exporter](https://github.com/open-telemetry/opentelemetry-collector-contrib/tree/main/exporter/prometheusexporter).

### Logs

In the container the migration and the server write JSON lines to stdout; only an error that stops the start, such as an unexpected one in a migration or a value Uvicorn refuses, is plain text. Read them with `docker compose logs app` (`-f` to follow). Docker keeps the last 100 MB of them. A line written during a request carries its trace as `otelTraceID` and `otelSpanID`, which are `0` elsewhere.

Over OTLP the same records arrive with their fields as attributes, with two differences. FastAPI exports its own record of an unhandled exception in an HTTP request, `Unhandled exception in FastAPI request`, and the application's `unhandled exception` line, with the same trace and bound fields, stays on stdout. Fields bound inside a `def` handler are on neither: it runs in a thread with its own copy of the context. A failed export, and OpenTelemetry's warnings about attributes it cannot send as they are, are reported on stdout only. If you also collect the container's output into the same backend, every record is stored twice: choose one.

### Sensitive data

In the server's log on stdout and in the exported log records, the values of fields and headers named `authorization`, `x-api-authorization`, `cookie`, `set-cookie`, `access_token`, `refresh_token` or `id_token` are redacted at any depth. Names match in any letter case, with `-` and `_` alike. Text inside messages is not searched.

The headers of these names are also redacted from the spans of outbound requests, which carry request and response headers only when `OTEL_INSTRUMENTATION_HTTP_CAPTURE_HEADERS_CLIENT_REQUEST` or `..._CLIENT_RESPONSE` ask for them. Expressions in `OTEL_INSTRUMENTATION_HTTP_CAPTURE_HEADERS_SANITIZE_FIELDS` redact further headers there.

Sign-in parameters (`code`, `state`, tokens and `client_secret`) and the keys of signed URLs are redacted from the URLs in spans, the access log, WebSocket connections included, and the log of outbound requests before they leave the application. The list is `SENSITIVE_QUERY_PARAMETERS`, in `backend/app/logging.py` and, for the browser, `frontend/src/telemetry/redact.ts`; change both. Exception messages are not redacted, and httpx2's `raise_for_status()` puts the full URL in its message. For anything else, OpenTelemetry's [guidance](https://opentelemetry.io/docs/security/handling-sensitive-data/) is not to collect it, or to redact it in a Collector. For example, to redact an `email` parameter:

```yaml
processors:
  transform:
    trace_statements:
      - replace_pattern(span.attributes["url.query"], "((?:^|&)email=)[^&]*", "$${1}REDACTED")
```

Add `transform` to the `processors` of the Collector's traces pipeline.

### Browser telemetry

`FRONTEND_OTEL_LOGS_ENDPOINT` and `FRONTEND_OTEL_TRACES_ENDPOINT` each turn on one signal. Each is the full URL that the browser posts to, for example `https://otel.example.com/v1/traces`: nothing is appended, and anything but an absolute `http` or `https` URL stops startup. The browser gets both, and its service name, from `/runtime-config.js` at each page load, so a change needs no rebuild.

- Reachability: the receiver must be reachable from users' browsers, not only from the Docker host.
- CORS: the receiver must allow the application's origin for `POST` with a `Content-Type` header; browsers send a preflight `OPTIONS` request first.
- CSP: a Content-Security-Policy must list the receiver's origin in `connect-src`.
- Credentials: never put them in these URLs or anywhere else the browser can read them; a URL with a user name or password stops startup. If the receiver needs authentication, put an operator-managed reverse proxy in front of it that adds the credentials.

Logs hold the page's errors: uncaught ones and those React recovers from. Those that a React or router error boundary catches are sent only by a production build; in development React logs them to the console instead. There are no browser metrics, by design.

To verify receipt, open the page, watch the browser's network panel for `POST …/v1/traces` after API requests, and find the spans in the backend: a browser request and the backend request it caused share one trace ID.

Keep `@opentelemetry/api` inside the range that the browser packages accept (1.10 today): pnpm only warns about a version outside it.

## Scheduled jobs

The application runs one APScheduler `AsyncIOScheduler` inside its single Uvicorn process, under `task dev` and in the container alike, whatever `WEB_CONCURRENCY` says. Do not add workers: each would run every scheduled job again.

Schedules are declared in code, in `register_jobs` in `backend/app/scheduler/jobs.py`, and recreated in memory at every start, so a schedule added while the application runs is gone after a restart.

### Collecting FPL's data

One job checks every minute, first a minute after the start. In this order, it collects whatever was never collected or has outlived its age limit:

| Collection | Data | Age limit | From 2 hours before a deadline until it |
| --- | --- | --- | --- |
| `bootstrap-static` | The gameweeks, clubs and players | 30 minutes | 5 minutes |
| `fixtures` | The fixtures | 30 minutes | 5 minutes |
| `set-piece-notes` | The clubs' set-piece notes | 24 hours | 24 hours |
| `live-points` | The players' points in the current gameweek | 2 minutes while one of its matches is in play, and otherwise 30 minutes | No different |
| `entry-leagues` | The connected entry's private classic leagues | 1 hour | 5 minutes |
| `my-team` | The connected entry's team | 1 hour | 5 minutes |
| `league-standings` | The standings of the selected league | 1 hour | 5 minutes |
| `rival-chips` | The chips that the entry's rivals in that league have played | 1 hour | 5 minutes |

A collection that does not apply is neither requested nor recorded:

- The last four apply only while an entry is connected, and the standings and the chips only while a league is selected too.
- The points apply only while there is a current gameweek, so not before the first deadline.
- The team applies only while the gameweek it is read by exists. That is the next one while the sign-in works (stored, not lapsed, and a vault that is ready), and otherwise the current one, for its public picks.

The points follow the matches of their gameweek:

- A match is in play from its kick-off time until it is provisionally finished.
- Once FPL has checked the gameweek's data, the points are collected once more, whatever their age, and then no more: their row has no expiry.
- Points fetched before the current gameweek's deadline are an earlier gameweek's, so a new current gameweek's points are collected at once.

`GET /api/sync/collectors` lists what became of each collection:

- One that succeeds clears its earlier failure and records when its data expires, if it does.
- Where FPL's 404 only says that it has nothing yet or any more, the collection succeeds: an entry that joined after the deadline has no public picks and keeps its last stored team, if any; a Free Hit in its first gameweek returns no team; a deleted league has no standings; and a rival without a history keeps the chips stored for them. Any other 404 is a failure.
- One that fails keeps what is stored, is recorded as failed, is logged at `error` with its traceback by the `app.sync.runner` logger, and is tried again at the next check. It does not stop the collections after it, although neither the fixtures nor the notes can be stored until the clubs are.
- Neither a failure nor a pause is recorded on one of the entry's four collections if the entry is disconnected or replaced before it is written, nor on the standings or the chips if another league is selected by then.

### Pausing while FPL updates the game

When FPL answers that it is updating the game, syncing pauses for 5 minutes from that answer. No sync requests anything from FPL then: what it was to collect, the collection that got the answer included, keeps its data and is recorded as paused, and is collected at the first check after the pause, whatever its age. The pause is logged once, at `warning`, and is forgotten at a restart.

### Collecting everything

Two things collect all that applies, whatever its age, the final points included:

- A second job, at 09:01 UK time on the morning after the last match of the current gameweek, by the stored kick-off times. It runs every day, and on other mornings it does nothing. A collection that fails in this run is recorded and logged in the same way, and the first job tries it again at each check until it succeeds, although its data is young, after a restart too. One that a pause held back is collected at the first check after the pause.
- `POST /api/sync`, on request. It answers with the collections as `GET /api/sync/collectors` lists them.

### One sync at a time

No two syncs run at once:

- A scheduled one that falls due while another is running is skipped, without requesting or recording anything. When the 09:01 run is skipped on a morning on which it had everything to collect, the next check collects all of it instead, once; a restart forgets this.
- A request made while another sync is running waits for it to finish, requesting nothing meanwhile, then collects everything, and is answered when that is done.

### Keeping the FPL sign-in

Another job runs every five minutes, first five minutes after the start, and refreshes the FPL sign-in's access token once it expires within ten minutes. Without a working sign-in (none stored, lapsed, or a vault that is not ready) it does nothing. `GET /api/auth/status` calls nobody signed in while the vault is not ready; the sign-in stays stored, and works again once the application is started with its key. A refresh that fails is logged at `warning` by the `app.auth.keep_alive` logger, leaves the stored sign-in as it is, and is tried again at the next run; one that FPL refuses with `invalid_grant` lapses the sign-in instead.

### Adding a job

Write the job in the package of its feature, and schedule it in `register_jobs` in `backend/app/scheduler/jobs.py`:

```python
from sqlalchemy.orm import Session, sessionmaker

from app.db import SessionFactoryDep
from app.scheduler.lifespan import SchedulerDep


def nightly_cleanup(session_factory: sessionmaker[Session]) -> None:
    with session_factory.begin() as session:
        ...


def register_jobs(scheduler: SchedulerDep, session_factory: SessionFactoryDep) -> None:
    scheduler.add_job(
        nightly_cleanup,
        "cron",
        hour=3,
        minute=15,
        timezone="Europe/London",
        kwargs={"session_factory": session_factory},
    )
```

`add_job` is APScheduler's own: its [user guide](https://apscheduler.readthedocs.io/en/3.x/userguide.html) describes the triggers and options. For this application:

- Put database work in a plain `def` job. It runs in a worker thread, while an `async def` job runs on the event loop, which the synchronous sessions would block. A job that also makes outbound calls is `async def`, and does each piece of database work through `run_in_threadpool` in its own short transaction, never holding one across an `await`.
- What a job uses is a parameter of `register_jobs`, a [lifespan dependency](https://fastapi.tiangolo.com/advanced/lifespan/), so it closes only after [the wait for the runs in progress](#stopping).
- An `async def` job can make outbound calls with the shared client, `HttpClientDep`.
- Open the job's own session with `session_factory.begin()`: committed on success, rolled back on error, always closed. Never hand a request's session to a job. The job's transaction holds SQLite's write lock from its first statement until it ends; other writes, and reads outside `ReadSessionDep`, wait for it at most five seconds and then fail with "database is locked", so keep the transaction short.
- A trigger's times are in UTC unless it names a `timezone`.
- A run may start up to 60 seconds late; a later one is skipped. Set `misfire_grace_time` on a job to change that.

### Failures and missed runs

An exception in a job is logged once, at `error` with its traceback, by the `apscheduler.executors.default` logger. It appears in the same JSON lines as every other log, and in the OTLP log export when that is on.

The job stays scheduled and runs again at its next time; nothing retries it. A run that is too late, or that would overlap the one before it, is skipped with a `warning` record.

### Stopping

When the server stops, it first drains requests, and the scheduler keeps running meanwhile. Then the scheduler starts no more runs and waits up to `SHUTDOWN_CLEANUP_TIMEOUT` seconds (15 by default) for the ones in progress, which can still use the database and the shared client. A code reload under `task dev` waits for them too.

An interrupted run is not resumed or retried. An `async def` run still going after that time is cancelled and gets up to one more second to clean up, and the log shows its `CancelledError`. A `def` run logs the same error, even when it goes on to finish, because its thread cannot be stopped: under `task dev` it ends with the server process, and in a container it keeps the process alive until it returns or `stop_grace_period` runs out (see [Shutdown budget](#shutdown-budget)).

Keep every run well within the budget; longer work belongs in a separate worker or service.

## Repository setup

Beyond [Required checks](#required-checks), GitHub needs only the lockfile policy applied and Dependabot alerts and security updates turned on, which init does. If it could not, run `gh api repos/<owner>/<repo>/actions/policies --input .github/lockfile-policy.json` from the repository's root for the policy, and `gh api -X PUT repos/<owner>/<repo>/vulnerability-alerts`, then the same for `automated-security-fixes`. The workflows run as soon as the repository has them, and Dependabot starts from `.github/dependabot.yml`.

Turn on the other security features you want under **Settings → Advanced Security**, such as private vulnerability reporting on a public repository. [GitHub's overview](https://docs.github.com/en/code-security/getting-started/github-security-features) says which of them are free for a public repository and which need a paid plan.

`.github/workflows/ci.yml` checks every pull request and every push to `main` with the same tasks contributors run, and can be started by hand (`workflow_dispatch`). Its `checks` job verifies `.github/workflows/actions.lock` against the workflows and the locked commits, then runs `task setup` and `task check`, and its `image` job lints the Dockerfile with hadolint, then runs `task setup` and `task image:check`, each on Ubuntu 26.04 on amd64. Both jobs keep Playwright's report, with a trace of any retried test, as an artifact for 30 days, and so does `release.yml`. The `image` job runs on pull requests only; on `main`, `release.yml` checks the image it publishes (see [Publishing](#publishing)).

### Dependabot updates merge themselves

On a Dependabot pull request, the `auto-merge` job in `ci.yml` runs only after `checks` and `image` have passed in that same run. The checks are the gate: the job then squash-merges the pull request whatever its updates are, major and security updates included, using the head commit that was checked, and starts `release.yml` and `ci.yml`, because a merge made with a workflow's own token [starts no workflow](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow#triggering-a-workflow-from-a-workflow). An update whose checks fail stays open for you. It uses only the workflow's built-in token: no App, no secret and no repository setting, so it also works in a private repository on GitHub Free, which has no auto-merge.

When GitHub refuses the merge, for example because of a conflict with `main` or a rule you added such as a required approval, the job fails visibly and the pull request stays open.

The job merges only the head commit that was checked. A commit that someone with write access pushes onto that branch merges with the update once the checks pass, with no review, so push such a fix as a separate pull request if it should be reviewed.

If a check, or the merge itself, fails for a reason that has nothing to do with the update, re-run the failed jobs, and the `auto-merge` job runs after them. Otherwise the pull request waits until Dependabot next rebases it.

### Required checks

`.github/required-checks.json` is a ruleset that requires `checks` and `image` on the default branch, as reported by GitHub Actions (integration ID 15368): without the ID, GitHub would accept a commit status of the same name from anyone with write access or any app allowed to post statuses. Init applied it when it set up this repository; if GitHub refused it then, apply it once, from the repository's root, with `gh api repos/<owner>/<repo>/rulesets --input .github/required-checks.json`. A private repository on GitHub Free cannot have rulesets.

With it, a repository admin's own push to `main` goes straight through, which is what lets the owner push the application's first commit, but an admin who merges a pull request before its checks pass has to choose to bypass the rule. Everyone else, and every bot, waits for `checks` and `image`. The file leaves "Require branches to be up to date before merging" off, so a Dependabot pull request that is behind `main` can still merge.

## Updating toolchain versions

Dependabot (`.github/dependabot.yml`) opens weekly pull requests, one per ecosystem for minor and patch updates and separate ones for major updates: uv in `backend/`, pnpm in `frontend/`, the Dockerfile's `FROM` lines, and the actions in the workflows and in `.github/actions/`. The Dockerfile's lines are pinned by digest, and all their updates, major ones included, share one pull request. All of them merge as described under [Dependabot updates merge themselves](#dependabot-updates-merge-themselves); exclude one you do not want with an `ignore` rule in `.github/dependabot.yml`, as the Python line is: that image stays on 3.15 until you move it, together with the `python3.15` in the `uv` image's tag.

Dependabot proposes a release only once it is seven days old (the `cooldown` in `.github/dependabot.yml`). Security updates do not wait, and neither do the `uv` and pnpm images, because ghcr.io gives Dependabot no publication date. For the Python image the seven days start again each time the tag is pushed.

Dependabot updates `.github/workflows/actions.lock` with each action. After changing a `uses:` line yourself, run `task actions:lock`; in a Claude Code session, the hook in `.claude/settings.json` does that after every edit under `.github/`. Dependabot does not update the Dockerfile's `# syntax=` line, which follows Docker's stable `1` channel, nor these, which you update by hand:

- Node.js: set the exact new release in `frontend/package.json` `devEngines.runtime.version`, run `pnpm --dir frontend install` (pnpm records the runtime in `pnpm-lock.yaml`), then `task check` and `task image:check`. That one declaration is what local development, the image build and CI use.
- TypeScript: TypeScript 7 is the `typescript7` alias (`npm:typescript`), and TypeScript 6 stays installed as `typescript` (`npm:@typescript/typescript6`) only because typescript-eslint and Hey API still need its compiler API. Update each with `pnpm --dir frontend add -D` and the same alias form, then `task check` and `task image:check`. Once stable releases of both tools support TypeScript 7, remove the TypeScript 6 alias, install TypeScript 7 as `typescript`, and drop `typescript7`.

## Licence

Choose the licence for your own work and add it as `LICENSE`. Third-party notices are kept in two places. `THIRD-PARTY-NOTICES` is maintained by hand: it holds the notices for source copied into this repository, starting with the template's MIT notice, and for any dependency that ships no licence file of its own. Keep it with the application. The image build generates `/app/static/.vite/license.md` from the frontend bundle's packages, Tailwind CSS, tw-animate-css and the Geist font.
