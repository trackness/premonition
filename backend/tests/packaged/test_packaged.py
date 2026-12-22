import json
import os
import subprocess
import time
import uuid

import httpx2
import pytest

pytestmark = pytest.mark.packaged


def api(method: str, path: str, **kwargs) -> httpx2.Response:
    return httpx2.request(method, os.environ["BASE_URL"] + path, **kwargs)


def test_the_application_and_its_migrations_run_as_the_dedicated_user(compose):
    status = compose("exec", "-T", "app", "cat", "/proc/1/status")
    assert "Uid:\t10001\t10001\t10001\t10001" in status
    assert "Gid:\t10001\t10001\t10001\t10001" in status
    assert (
        compose("exec", "-T", "app", "stat", "-c", "%u:%g", "/data/app.db").strip()
        == "10001:10001"
    )


def test_one_process_serves_whatever_web_concurrency_says(compose):
    # compose.check.yaml sets it to 2. Every extra process would start its own scheduler and run every job again.
    events = [
        json.loads(line)["event"]
        for line in compose("logs", "--no-log-prefix", "app").splitlines()
    ]
    running = [event for event in events if event.startswith("Uvicorn running on")]
    assert events.count("scheduler started") == len(running) > 0


def test_an_intentional_stop_finishes_within_the_shutdown_budget(
    compose, inspect, restore_stack
):
    budget = float(
        compose(
            "exec",
            "-T",
            "app",
            "python",
            "-c",
            "import os; from app.settings import get_settings; print(int(os.environ['UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN']) + get_settings().shutdown_cleanup_timeout)",
        )
    )
    restarts = int(inspect("{{.RestartCount}}"))
    shutdowns = compose("logs", "--no-log-prefix", "app").count(
        "Application shutdown complete."
    )
    started = time.monotonic()
    compose("stop")
    assert time.monotonic() - started < budget
    assert (
        inspect("{{.State.Status}} {{.State.ExitCode}} {{.RestartCount}}")
        == f"exited 143 {restarts}"
    )
    assert (
        compose("logs", "--no-log-prefix", "app").count(
            "Application shutdown complete."
        )
        == shutdowns + 1
    )


def test_a_stop_right_after_the_start_is_not_ignored(compose, inspect, restore_stack):
    compose("stop")
    compose("start")
    compose("stop")
    # 137 is Docker's kill once stop_grace_period has run out.
    assert inspect("{{.State.ExitCode}}") == "143"


def test_a_backup_restores_into_a_fresh_volume(compose, up, tmp_path, restore_stack):
    name = f"Restored {uuid.uuid4()}"
    compose(
        "exec",
        "-T",
        "app",
        "python",
        "-c",
        "import sqlite3, sys; from datetime import UTC, datetime, timedelta; now = datetime.now(UTC); db = sqlite3.connect('/data/app.db'); db.execute('INSERT INTO gameweek VALUES (?, ?, ?, ?, ?, ?, ?)', (1, sys.argv[1], '2026-08-15T17:30:00+00:00', 0, 1, 0, 0)); db.execute('INSERT INTO collector_snapshot VALUES (?, ?, ?, ?, ?)', ('bootstrap-static', now.isoformat(), (now + timedelta(days=1)).isoformat(), 'ok', None)); db.commit()",
        name,
    )
    snapshot = tmp_path / "app-backup.db"
    with snapshot.open("wb") as out:
        compose("exec", "-T", "app", "python", "-m", "app.backup", stdout=out)
    assert snapshot.read_bytes().startswith(b"SQLite format 3\x00")
    compose("down", "--volumes")
    with snapshot.open("rb") as backup:
        compose(
            "run",
            "--rm",
            "--no-deps",
            "-T",
            "app",
            "python",
            "-m",
            "app.restore",
            stdin=backup,
        )
    up()
    answer = api("GET", "/api/fpl/gameweeks").json()
    assert any(g["name"] == name for g in answer["items"])


def test_a_failed_migration_starts_no_server(compose, restore_stack):
    # As after a return to an older image, which does not know the database's revision.
    compose(
        "exec",
        "-T",
        "app",
        "python",
        "-c",
        "import sqlite3; db = sqlite3.connect('/data/app.db'); db.execute(\"UPDATE alembic_version SET version_num = 'newer'\"); db.commit()",
    )
    failed = subprocess.run(
        ["docker", "compose", "run", "--rm", "--no-deps", "-T", "app"],
        stdout=subprocess.PIPE,
        text=True,
        timeout=60,
        check=False,
    )
    compose("down", "--volumes")
    assert failed.returncode != 0
    assert "Can't locate revision" in failed.stdout
    assert "Started server process" not in failed.stdout
