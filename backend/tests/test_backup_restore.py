from pathlib import Path

import pytest

from app.restore import SQLITE_HEADER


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
