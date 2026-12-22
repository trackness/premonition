# syntax=docker/dockerfile:1
FROM ghcr.io/pnpm/pnpm:12.30.1@sha256:3124aecab7198bf53e203bad0cb9bb21e07840bffaad6482737bc7ec28c4a448 AS frontend
WORKDIR /frontend
COPY --link frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
# Also installs the Node.js that devEngines.runtime declares. node_modules only links to it in pnpm's store, which a cache mount would leave out of the layer.
RUN pnpm install --frozen-lockfile
COPY --link frontend/ ./
# Vite lists only the packages in JavaScript chunks; these three reach the build through CSS.
RUN pnpm run build && cat \
    node_modules/@fontsource-variable/geist/LICENSE \
    node_modules/tailwindcss/LICENSE \
    node_modules/tw-animate-css/LICENSE >> dist/.vite/license.md

FROM ghcr.io/astral-sh/uv:0.13.15-python3.15-trixie-slim@sha256:13f26d88c3acd9b155db42e52d4d6e5620d94f5f6617dee5461dfdf550fb4df6 AS backend-build
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_NO_DEV=1 UV_PYTHON_DOWNLOADS=0
WORKDIR /app
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=backend/uv.lock,target=uv.lock \
    uv sync --frozen --no-install-project --no-editable
COPY --link backend/ ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-editable

FROM python:3.15-slim-trixie@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e
RUN apt-get update \
    && apt-get install -y --no-install-recommends tini=0.19.* \
    && rm -rf /var/lib/apt/lists/*
RUN groupadd --gid 10001 app \
    && useradd --no-log-init --uid 10001 --gid 10001 --no-create-home app \
    && install -d -o 10001 -g 10001 /data
COPY --link --from=backend-build /app/.venv /app/.venv
COPY --link backend/pyproject.toml backend/log_config.json /app/
COPY --link backend/migrations /app/migrations
COPY --link --from=frontend /frontend/dist /app/static
COPY --link THIRD-PARTY-NOTICES /app/
ENV PATH=/app/.venv/bin:$PATH DATABASE_PATH=/data/app.db STATIC_DIR=/app/static UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN=10
WORKDIR /app
USER 10001:10001
EXPOSE 8000
VOLUME /data
HEALTHCHECK --start-period=60s CMD ["python", "-m", "app.healthcheck"]
# PID 1 ignores a stop signal it has no handler for: the migration has none, and Uvicorn only once it has imported the application.
ENTRYPOINT ["/usr/bin/tini", "--"]
# Every worker would start its own scheduler, so WEB_CONCURRENCY must not add any.
CMD ["sh", "-c", "alembic -q upgrade head && exec uvicorn app.main:create_app --factory --host 0.0.0.0 --workers 1 --reset-contextvars --log-config log_config.json"]
