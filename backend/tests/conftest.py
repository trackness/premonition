import asyncio
import contextlib
import io
import json
import logging
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from collections import defaultdict
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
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
from sqlalchemy.event import listens_for

from app.db import get_engine, get_read_engine, get_session_factory
from app.fpl.client import get_retry_sleep
from app.http_client import get_http_client, get_rate_limiters
from app.logging import configure_logging
from app.main import create_app
from app.settings import Settings, SettingsDep, get_settings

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
def retry_waits() -> list[float]:
    """The seconds `app` was to wait between attempts, in order. It sleeps none of them."""
    return []


@pytest.fixture
def app(alembic_config, offline_fpl, retry_waits):
    command.upgrade(alembic_config, "head")
    app = create_app()

    async def offline_client() -> AsyncIterator[httpx2.AsyncClient]:
        transport = httpx2.MockTransport(offline_fpl.handle)
        async with httpx2.AsyncClient(transport=transport) as client:
            yield client

    async def no_rate_limits():
        yield defaultdict(contextlib.nullcontext)

    async def record_wait(seconds: float) -> None:
        retry_waits.append(seconds)

    async def recorded_retry_sleep():
        yield record_wait

    app.dependency_overrides[get_http_client] = offline_client
    app.dependency_overrides[get_retry_sleep] = recorded_retry_sleep
    # A test of the rate itself deletes this one.
    app.dependency_overrides[get_rate_limiters] = no_rate_limits
    return app


@pytest.fixture
def engine(app, settings):
    """An engine of the test's own, on the application's database."""
    with get_engine(settings) as engine:
        yield engine


@pytest.fixture
def session_factory(engine):
    return get_session_factory(engine)


@pytest.fixture
def reversed_reads(app):
    """SQLite reverses any row order that a query of `ReadSessionDep` does not state."""

    @contextlib.contextmanager
    def reversed_read_engine(settings: SettingsDep):
        with get_read_engine(settings) as engine:

            @listens_for(engine, "connect")
            def reverse(dbapi_connection, connection_record):
                dbapi_connection.execute("PRAGMA reverse_unordered_selects=ON")

            yield engine

    app.dependency_overrides[get_read_engine] = reversed_read_engine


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


# Offsets that move each kind of recorded number out of the range FPL uses.
ENTRY_OFFSET = 90_000_000
TEAM_OFFSET = 900
ELEMENT_OFFSET = 90_000
FIXTURE_OFFSET = 9_000
CODE_OFFSET = 9_000_000


def _read_fpl(file: str) -> Any:
    return json.loads((BACKEND / "tests" / "data" / "fpl" / f"{file}.json").read_text())


def _moved(number: int | None, offset: int) -> int | None:
    return None if number is None else number + offset


def _made_up_club_name(team: int) -> str:
    return f"Club {team}"


def _made_up_badge(url: str | None, entry: int) -> str | None:
    return url and f"https://example.test/badges/{entry}.png"


def _made_up_leagues() -> dict[int | None, int | None]:
    """Private leagues first, then public ones, then those only a contest or cup names."""
    leagues = _read_fpl("entry-1")["leagues"]
    recorded = dict.fromkeys(
        [
            *(
                league["id"]
                for league in sorted(
                    leagues["classic"], key=lambda league: league["league_type"] == "s"
                )
            ),
            *(
                contest["league"]
                for contest in _read_fpl("bootstrap-static")["contests"]
            ),
            *(match["league"] for match in leagues["cup_matches"]),
        ]
    )
    return {None: None} | {
        league: number for number, league in enumerate(recorded, start=80_000_001)
    }


def _make_up_bootstrap(data: Any) -> None:
    leagues = _made_up_leagues()
    for contest in data["contests"]:
        contest["name"] = f"Made-up Contest {contest['id']}"
        contest["slug"] = f"made-up-contest-{contest['id']}"
        contest["league"] = leagues[contest["league"]]
    for event in data["events"]:
        for key in (
            "top_element",
            "most_selected",
            "most_captained",
            "most_vice_captained",
            "most_transferred_in",
        ):
            event[key] = _moved(event[key], ELEMENT_OFFSET)
        if event["top_element_info"]:
            event["top_element_info"]["id"] += ELEMENT_OFFSET
        event["highest_scoring_entry"] = _moved(
            event["highest_scoring_entry"], ENTRY_OFFSET
        )
    for team in data["teams"]:
        team["short_name"] = f"C{team['id']:02}"
        team["id"] += TEAM_OFFSET
        team["name"] = _made_up_club_name(team["id"])
        team["code"] += CODE_OFFSET
        team["pulse_id"] += CODE_OFFSET
    for element in data["elements"]:
        order = element["id"]
        number = order + ELEMENT_OFFSET
        code = element["code"] + CODE_OFFSET
        element.update(
            id=number,
            code=code,
            opta_code=f"p{code}",
            photo=f"{code}.jpg",
            first_name=f"First{number}",
            second_name=f"Second{number}",
            web_name=f"Player{number}",
            team=element["team"] + TEAM_OFFSET,
            team_code=element["team_code"] + CODE_OFFSET,
        )
        if element["known_name"]:
            element["known_name"] = f"Known{number}"
        if element["birth_date"]:
            element["birth_date"] = (date(1990, 1, 1) + timedelta(order)).isoformat()
        element["news"] = re.sub(
            r"(?<=^Has joined ).+?(?= permanently$| on loan )",
            "Made-up Town",
            element["news"],
        )
        if element["scout_news_link"]:
            element["scout_news_link"] = f"https://example.test/news/{number}"


def _make_up_fixtures(data: Any) -> None:
    for fixture in data:
        fixture["id"] += FIXTURE_OFFSET
        fixture["code"] += CODE_OFFSET
        fixture["pulse_id"] += CODE_OFFSET
        fixture["team_h"] += TEAM_OFFSET
        fixture["team_a"] += TEAM_OFFSET
        for stat in fixture["stats"]:
            for player in stat["a"] + stat["h"]:
                player["element"] += ELEMENT_OFFSET


def _make_up_live(data: Any) -> None:
    for element in data["elements"]:
        element["id"] += ELEMENT_OFFSET
        for explain in element["explain"]:
            explain["fixture"] += FIXTURE_OFFSET


def _make_up_set_piece_notes(data: Any) -> None:
    for team in data["teams"]:
        team["id"] += TEAM_OFFSET


def _make_up_entry(data: Any) -> None:
    leagues = _made_up_leagues()
    data["id"] += ENTRY_OFFSET
    data["favourite_team"] = _moved(data["favourite_team"], TEAM_OFFSET)
    data["club_badge_src"] = _made_up_badge(data["club_badge_src"], data["id"])
    for league in data["leagues"]["classic"]:
        league["id"] = leagues[league["id"]]
        league["cup_league"] = leagues[league["cup_league"]]
        league["admin_entry"] = _moved(league["admin_entry"], ENTRY_OFFSET)
        for phase in league["active_phases"]:
            phase["league_id"] = leagues[phase["league_id"]]
        kind, _, club = (league["short_name"] or "").partition("-")
        if kind == "team":
            number = int(club) + TEAM_OFFSET
            league.update(name=_made_up_club_name(number), short_name=f"team-{number}")
        elif kind == "brd":
            league.update(name="Made-up Broadcaster League", short_name="brd-made-up")
    for match in data["leagues"]["cup_matches"]:
        match["id"] += ENTRY_OFFSET
        match["league"] = leagues[match["league"]]
        for key in ("entry_1_entry", "entry_2_entry"):
            match[key] = _moved(match[key], ENTRY_OFFSET)


def _make_up_standings(data: Any) -> None:
    league = data["league"]
    league["id"] = _made_up_leagues()[league["id"]]
    league["admin_entry"] = _moved(league["admin_entry"], ENTRY_OFFSET)
    for result in data["standings"]["results"]:
        result["entry"] += ENTRY_OFFSET
        result["club_badge_src"] = _made_up_badge(
            result["club_badge_src"], result["entry"]
        )


# The recorded answers, by the name a test asks for.
RECORDED_FPL: dict[str, tuple[str, Callable[[Any], None]]] = {
    "bootstrap-static": ("bootstrap-static", _make_up_bootstrap),
    "fixtures": ("fixtures", _make_up_fixtures),
    "event-16-live": ("event-16-live", _make_up_live),
    "set-piece-notes": ("set-piece-notes", _make_up_set_piece_notes),
    "entry-90000001": ("entry-1", _make_up_entry),
    # A history names no club, player, league or entry.
    "entry-90000001-history": ("entry-1-history", lambda data: None),
    "leagues-classic-80000001-standings": (
        "leagues-classic-1524-standings",
        _make_up_standings,
    ),
}


@pytest.fixture
def fpl() -> Callable[[str], Any]:
    """FPL's answers with made-up IDs: `fpl("entry-90000001")`.

    A file in `data/fpl/` that is not a recorded answer already holds made-up IDs
    and comes back as it is.
    """

    def answer(name: str) -> Any:
        if name in RECORDED_FPL:
            file, make_up = RECORDED_FPL[name]
            data = _read_fpl(file)
            make_up(data)
            return data
        assert name not in {file for file, _ in RECORDED_FPL.values()}, name
        return _read_fpl(name)

    return answer


FPL_API = "https://fantasy.premierleague.com/api/"

# Where FPL serves each recorded answer, under FPL_API.
RECORDED_FPL_PATHS = {
    "bootstrap-static/": "bootstrap-static",
    "fixtures/": "fixtures",
    "event/16/live/": "event-16-live",
    "team/set-piece-notes/": "set-piece-notes",
    "entry/90000001/": "entry-90000001",
    "entry/90000001/history/": "entry-90000001-history",
    "leagues-classic/80000001/standings/": "leagues-classic-80000001-standings",
}


@dataclass
class Hold:
    """Requests that wait: `arrived` is set by the first, `release()` answers them all."""

    arrived: threading.Event = field(default_factory=threading.Event)
    released: threading.Event = field(default_factory=threading.Event)

    def release(self) -> None:
        self.released.set()


class OfflineFpl:
    """Stands in for FPL. It serves the recorded answers and what a test adds, and nothing else.

    A URL is matched whole, its query included.
    """

    def __init__(self, fpl: Callable[[str], Any]) -> None:
        self.requests: list[httpx2.Request] = []
        self._fpl = fpl
        self._answers: dict[tuple[str, str], list[httpx2.Response | Exception]] = {}
        self._holds: dict[tuple[str, str], Hold] = {}

    def answer(
        self, url: str, *answers: httpx2.Response | Exception, method: str = "GET"
    ) -> None:
        """Answer successive requests with `answers` in turn, and later ones with the last.

        An exception is raised as the failure of the request: `httpx2.ConnectError("refused")`.
        """
        assert answers
        self._answers[method, url] = list(answers)

    def hold(self, url: str, method: str = "GET") -> Hold:
        """Keep the answers to these requests back until the test releases them."""
        hold = self._holds[method, url] = Hold()
        return hold

    async def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        key = request.method, str(request.url)
        # Taken on arrival, so that a sequence follows the order of the requests.
        answer = self._next_answer(*key)
        if hold := self._holds.get(key):
            hold.arrived.set()
            # Polled: a test releases from its own thread, not from the application's loop.
            async with asyncio.timeout(10):
                while not hold.released.is_set():
                    await asyncio.sleep(0.005)
        if isinstance(answer, Exception):
            raise answer
        # A copy, because a response can be read only as the answer to one request.
        return httpx2.Response(
            answer.status_code, headers=answer.headers, content=answer.content
        )

    def _next_answer(self, method: str, url: str) -> httpx2.Response | Exception:
        if answers := self._answers.get((method, url)):
            return answers.pop(0) if len(answers) > 1 else answers[0]
        path = url.removeprefix(FPL_API)
        if method == "GET" and path != url and path in RECORDED_FPL_PATHS:
            return httpx2.Response(200, json=self._fpl(RECORDED_FPL_PATHS[path]))
        raise AssertionError(f"the offline FPL does not serve {method} {url}")


@pytest.fixture
def offline_fpl(fpl) -> OfflineFpl:
    """The FPL that `app` calls: add answers and read `requests` here."""
    return OfflineFpl(fpl)
