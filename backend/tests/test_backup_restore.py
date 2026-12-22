import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.auth.vault import key_fingerprint
from app.db import get_read_engine
from app.fpl.models import Gameweek
from app.main import create_app
from app.restore import SQLITE_HEADER
from app.settings import Settings, get_settings


def add_gameweek(session_factory) -> None:
    with session_factory.begin() as session:
        session.add(
            Gameweek(
                id=1,
                name="Gameweek 1",
                deadline_time=datetime(2026, 8, 15, 17, 30, tzinfo=UTC),
                is_current=False,
                is_next=True,
                finished=False,
                data_checked=False,
            )
        )


def test_backup_of_a_missing_database_fails_and_writes_nothing(run_module, tmp_path):
    missing = tmp_path / "missing.db"
    result = run_module("app.backup", DATABASE_PATH=str(missing))
    assert result.returncode == 1
    assert result.stdout == b""
    assert not missing.exists()


@pytest.mark.parametrize(
    "snapshot",
    [b"", b"not a database\n", SQLITE_HEADER + bytes(84)],
    ids=["empty", "text", "header-only"],
)
def test_restore_rejects_input_that_is_not_a_sqlite_database(
    run_module, tmp_path, snapshot
):
    target = tmp_path / "data" / "app.db"
    result = run_module("app.restore", DATABASE_PATH=str(target), stdin=snapshot)
    assert result.returncode == 1
    assert not any(
        target.parent.iterdir()
    )  # neither the database nor a temporary file is left


def test_restore_refuses_to_replace_an_existing_database(app, settings, run_module):
    before = settings.database_path.read_bytes()
    result = run_module("app.restore", stdin=before)
    assert result.returncode == 1
    assert settings.database_path.read_bytes() == before


@pytest.mark.parametrize("suffix", ["-wal", "-journal"])
def test_restore_refuses_a_leftover_log_of_the_old_database(
    app, settings, run_module, tmp_path, suffix
):
    target = tmp_path / "restored.db"
    Path(f"{target}{suffix}").write_bytes(b"old")
    result = run_module(
        "app.restore",
        DATABASE_PATH=str(target),
        stdin=settings.database_path.read_bytes(),
    )
    assert result.returncode == 1
    assert not target.exists()


def test_a_backup_includes_writes_still_in_the_write_ahead_log(
    client, settings, session_factory, run_module, tmp_path
):
    add_gameweek(session_factory)
    # The open engine has not checkpointed the log into the database file.
    assert Path(f"{settings.database_path}-wal").stat().st_size > 0

    backup = run_module("app.backup")
    assert backup.returncode == 0

    restored = tmp_path / "restored" / "app.db"
    result = run_module("app.restore", DATABASE_PATH=str(restored), stdin=backup.stdout)
    assert result.returncode == 0
    with closing(sqlite3.connect(restored)) as db:
        assert db.execute("SELECT name FROM gameweek").fetchall() == [("Gameweek 1",)]


def test_a_restore_under_another_key_is_a_key_mismatch(
    app, run_module, monkeypatch, tmp_path
):
    key_a, key_b = "a" * 32, "b" * 32
    restored = tmp_path / "restored" / "app.db"

    def status_under(key: str) -> dict:
        monkeypatch.setenv("PREMONITION_MASTER_KEY", key)
        get_settings.cache_clear()
        with TestClient(create_app()) as client:
            return client.get("/api/auth/status").json()

    assert status_under(key_a)["vault_status"] == "READY"
    backup = run_module("app.backup")
    assert backup.returncode == 0
    result = run_module("app.restore", DATABASE_PATH=str(restored), stdin=backup.stdout)
    assert result.returncode == 0
    monkeypatch.setenv("DATABASE_PATH", str(restored))

    mismatch = status_under(key_b)
    assert mismatch["vault_status"] == "KEY_MISMATCH"
    # The status names the key the data is encrypted under, not the configured one.
    assert mismatch["key_fingerprint"] == key_fingerprint(key_a)
    with closing(sqlite3.connect(restored)) as db:
        assert db.execute("SELECT key_fingerprint FROM vault_key").fetchall() == [
            (key_fingerprint(key_a),)
        ]
    assert status_under(key_a) == {
        "vault_status": "READY",
        "key_fingerprint": key_fingerprint(key_a),
        "entry_id": None,
        "sign_in_status": "NOT_SIGNED_IN",
        "lapsed_at": None,
    }


def test_restore_rejects_a_snapshot_that_lost_its_last_byte(
    client, session_factory, run_module, tmp_path
):
    add_gameweek(session_factory)
    backup = run_module("app.backup")
    assert backup.returncode == 0, backup.stderr
    target = tmp_path / "restored" / "app.db"
    result = run_module(
        "app.restore", DATABASE_PATH=str(target), stdin=backup.stdout[:-1]
    )
    assert result.returncode == 1
    assert not any(target.parent.iterdir())


def test_server_backup_and_restore_agree_on_a_path_with_url_characters(
    settings, request, run_module, tmp_path
):
    settings.database_path = tmp_path / "a%20b?c.db"
    request.getfixturevalue("client")
    add_gameweek(request.getfixturevalue("session_factory"))
    backup = run_module("app.backup", DATABASE_PATH=str(settings.database_path))
    assert backup.returncode == 0, backup.stderr
    target = tmp_path / "restored" / "a%20b?c.db"
    restore = run_module("app.restore", DATABASE_PATH=str(target), stdin=backup.stdout)
    assert restore.returncode == 0, restore.stderr
    with (
        get_read_engine(Settings(database_path=target)) as engine,
        engine.connect() as connection,
    ):
        assert connection.scalars(select(Gameweek.name)).all() == ["Gameweek 1"]
