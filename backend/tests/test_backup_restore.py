import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import get_read_engine
from app.owners.models import Owner
from app.restore import SQLITE_HEADER
from app.settings import Settings

TOM = {"kind": "cat", "name": "Tom", "lives": 9}


def test_backup_snapshots_the_running_database_and_restore_recovers_it(
    client, run_module, tmp_path
):
    assert (
        client.post("/api/owners", json={"name": "Ada", "pets": [TOM]}).status_code
        == 201
    )
    backup = run_module("app.backup")
    assert backup.returncode == 0, backup.stderr
    assert backup.stdout.startswith(SQLITE_HEADER)
    target = tmp_path / "restored" / "app.db"
    restore = run_module("app.restore", DATABASE_PATH=str(target), stdin=backup.stdout)
    assert restore.returncode == 0, restore.stderr
    with closing(sqlite3.connect(target)) as db:
        assert db.execute("SELECT name FROM owner").fetchall() == [("Ada",)]


def test_server_backup_and_restore_agree_on_a_path_with_url_characters(
    settings, request, run_module, tmp_path
):
    settings.database_path = tmp_path / "a%20b?c.db"
    client = request.getfixturevalue("client")
    assert (
        client.post("/api/owners", json={"name": "Ada", "pets": [TOM]}).status_code
        == 201
    )
    backup = run_module("app.backup", DATABASE_PATH=str(settings.database_path))
    assert backup.returncode == 0, backup.stderr
    target = tmp_path / "restored" / "a%20b?c.db"
    restore = run_module("app.restore", DATABASE_PATH=str(target), stdin=backup.stdout)
    assert restore.returncode == 0, restore.stderr
    with (
        get_read_engine(Settings(database_path=target)) as engine,
        engine.connect() as connection,
    ):
        assert connection.scalars(select(Owner.name)).all() == ["Ada"]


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


def test_restore_rejects_a_snapshot_that_lost_its_last_byte(
    client, run_module, tmp_path
):
    assert (
        client.post("/api/owners", json={"name": "Ada", "pets": [TOM]}).status_code
        == 201
    )
    backup = run_module("app.backup")
    assert backup.returncode == 0, backup.stderr
    target = tmp_path / "restored" / "app.db"
    result = run_module(
        "app.restore", DATABASE_PATH=str(target), stdin=backup.stdout[:-1]
    )
    assert result.returncode == 1
    assert not any(target.parent.iterdir())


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
