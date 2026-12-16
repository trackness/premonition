import asyncio
import contextlib
import io
import json
import logging
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx2
import pytest
import structlog
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
    ExportLogsServiceRequest,
)
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsServiceRequest,
)
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)
from sqlalchemy import event
from sqlalchemy.orm import Session

from app.db import get_engine, get_session_factory
from app.logging import configure_logging
from app.main import create_app
from app.settings import Settings, get_settings

BACKEND = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch):
    settings = {name.upper() for name in Settings.model_fields}
    for name in list(os.environ):
        if name in settings or name.startswith(("OTEL_", "FRONTEND_OTEL_", "UVICORN_")):
            monkeypatch.delenv(name)


@pytest.fixture(autouse=True)
def restored_logging():
    # pytest attaches the same capture handlers in every phase, so the list saved
    # during setup is exactly what teardown must keep.
    root = logging.getLogger()
    level, handlers = root.level, root.handlers[:]
    yield
    root.setLevel(level)
    root.handlers[:] = handlers
    structlog.reset_defaults()


@pytest.fixture
def settings(tmp_path, monkeypatch):
    # Off a developer's backend/.env.
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "app.db"))
    get_settings.cache_clear()
    yield get_settings()
    get_settings.cache_clear()


@pytest.fixture
def alembic_config(settings):
    return Config(toml_file=BACKEND / "pyproject.toml")


@pytest.fixture
def app(alembic_config):
    command.upgrade(alembic_config, "head")
    return create_app()


@pytest.fixture
def engine(app, settings):
    """An engine of the test's own, on the application's database."""
    with get_engine(settings) as engine:
        yield engine


@pytest.fixture
def session_factory(engine):
    return get_session_factory(engine)


@pytest.fixture
def sessions(monkeypatch):
    seen = SimpleNamespace(begun=[], closed=[], on_event_loop=0)

    def record_begin(session, transaction, connection):
        seen.begun.append(session)
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop()
            seen.on_event_loop += 1

    event.listen(Session, "after_begin", record_begin)

    close = Session.close

    def record_close(self):
        seen.closed.append(self)
        close(self)

    # SQLAlchemy has no session close event.
    monkeypatch.setattr(Session, "close", record_close)
    yield seen
    event.remove(Session, "after_begin", record_begin)


@pytest.fixture
def logs(app, settings):
    stream = io.StringIO()
    configure_logging(settings.log_level, stream)
    return lambda: [json.loads(line) for line in stream.getvalue().splitlines()]


@pytest.fixture
def client(app):
    with TestClient(app) as client:
        yield client


@pytest.fixture
def server_env(tmp_path) -> Callable[..., dict[str, str]]:
    # PYTHON_DOTENV_DISABLED keeps every started process off a developer's backend/.env.
    def build(**overrides: str) -> dict[str, str]:
        return {
            **os.environ,
            "DATABASE_PATH": str(tmp_path / "app.db"),
            "PYTHON_DOTENV_DISABLED": "1",
            **overrides,
        }

    return build


@pytest.fixture
def run_module(server_env) -> Callable[..., subprocess.CompletedProcess[bytes]]:
    def run(
        module: str, stdin: bytes = b"", **env: str
    ) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(
            [sys.executable, "-m", module],
            env=server_env(**env),
            input=stdin,
            capture_output=True,
            timeout=60,
            check=False,
        )

    return run


@dataclass
class Server:
    url: str
    process: subprocess.Popen[bytes]
    log: Path

    def stop(self) -> list[dict[str, Any]]:
        self.process.send_signal(signal.SIGINT)
        assert self.process.wait(timeout=30) == 0
        return [json.loads(line) for line in self.log.read_text().splitlines()]


@pytest.fixture
def start_server(server_env, tmp_path):
    started: list[Server] = []

    def start(
        *args: str,
        app: str = "app.main:create_app",
        **env: str,
    ) -> Server:
        log = tmp_path / f"server-{len(started)}.log"
        # As the image does, the server starts on a migrated database.
        subprocess.run(
            [sys.executable, "-m", "alembic", "-q", "upgrade", "head"],
            cwd=BACKEND,
            env=server_env(**env),
            check=True,
            timeout=60,
        )
        # Uvicorn gets the open socket: another process could take a port that is only chosen here.
        with (
            socket.create_server(("127.0.0.1", 0)) as listener,
            log.open("wb") as sink,
        ):
            port = listener.getsockname()[1]
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    app,
                    "--factory",
                    "--reset-contextvars",
                    "--log-config",
                    "log_config.json",
                    "--fd",
                    str(listener.fileno()),
                    *args,
                ],
                cwd=BACKEND,
                env=server_env(**env),
                pass_fds=[listener.fileno()],
                stdout=sink,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        server = Server(f"http://127.0.0.1:{port}", process, log)
        started.append(server)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            assert process.poll() is None, log.read_text()
            with contextlib.suppress(httpx2.TransportError):
                if httpx2.get(f"{server.url}/healthz").status_code == 200:
                    return server
            time.sleep(0.1)
        pytest.fail(f"the server did not answer within 20 seconds:\n{log.read_text()}")

    yield start
    for server in started:
        # The group includes the --reload worker, which outlives a killed reloader.
        # macOS reports a group left with only an unreaped zombie as EPERM.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(server.process.pid, signal.SIGKILL)
        server.process.wait()


@dataclass
class OtlpRequest:
    path: str
    message: Any


OTLP_REQUESTS = {
    "/v1/traces": ExportTraceServiceRequest,
    "/v1/metrics": ExportMetricsServiceRequest,
    "/v1/logs": ExportLogsServiceRequest,
}


class OtlpReceiver:
    def __init__(self) -> None:
        self.requests: list[OtlpRequest] = []
        receiver = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"]))
                receiver.requests.append(
                    OtlpRequest(
                        self.path,
                        OTLP_REQUESTS[self.path].FromString(body),
                    )
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/x-protobuf")
                self.end_headers()

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def shutdown(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def spans(self) -> list[Any]:
        return [
            span
            for request in self.requests
            if request.path == "/v1/traces"
            for resource in request.message.resource_spans
            for scope in resource.scope_spans
            for span in scope.spans
        ]

    def log_records(self) -> list[Any]:
        return [
            record
            for request in self.requests
            if request.path == "/v1/logs"
            for resource in request.message.resource_logs
            for scope in resource.scope_logs
            for record in scope.log_records
        ]

    def metric_names(self) -> set[str]:
        return {
            metric.name
            for request in self.requests
            if request.path == "/v1/metrics"
            for resource in request.message.resource_metrics
            for scope in resource.scope_metrics
            for metric in scope.metrics
        }

    @staticmethod
    def attributes(key_values: Any) -> dict[str, object]:
        return {
            item.key: getattr(item.value, item.value.WhichOneof("value"))
            for item in key_values
        }


@pytest.fixture
def otlp_receiver():
    receiver = OtlpReceiver()
    yield receiver
    receiver.shutdown()
