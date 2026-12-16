import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from alembic import command
from alembic.util import CommandError

CHAINS = Path(__file__).parent


@pytest.fixture
def chain(alembic_config):
    def use(name):
        alembic_config.set_main_option("path_separator", "newline")
        alembic_config.set_main_option(
            "version_locations", f"{CHAINS / 'base'}\n{CHAINS / name}"
        )
        return alembic_config

    return use


@pytest.fixture
def query(settings):
    def run(sql):
        with closing(sqlite3.connect(settings.database_path)) as db:
            return db.execute(sql).fetchall()

    return run


def test_recreating_a_table_keeps_the_rows_that_refer_to_it(chain, query):
    config = chain("clean")
    command.upgrade(config, "head")
    assert query("SELECT * FROM parent") == [(1, "parent", None)]
    assert query("SELECT * FROM child") == [(1, 1)]
    command.downgrade(config, "-1")
    assert query("SELECT * FROM parent") == [(1, "parent")]
    assert query("SELECT * FROM child") == [(1, 1)]


def test_a_revision_that_breaks_a_reference_is_rolled_back(chain, query):
    config = chain("orphan")
    command.upgrade(config, "a1")
    with pytest.raises(CommandError, match="broken foreign keys after b2"):
        command.upgrade(config, "head")
    assert query("SELECT version_num FROM alembic_version") == [("a1",)]
    assert query("SELECT * FROM parent") == [(1, "parent")]


def test_offline_mode_is_refused(alembic_config):
    with pytest.raises(CommandError, match=r"offline \(--sql\) mode is not supported"):
        command.upgrade(alembic_config, "head", sql=True)


def test_an_upgrade_gathers_statistics_for_the_query_planner(
    alembic_config, settings, query
):
    command.upgrade(alembic_config, "head")
    with closing(sqlite3.connect(settings.database_path)) as db, db:
        db.execute(
            "INSERT INTO gameweek (id, name, deadline_time, is_current, is_next,"
            " finished, data_checked) VALUES (1, 'Gameweek 1', '2026-08-15 10:00:00',"
            " 0, 0, 0, 0)"
        )
        db.execute(
            "INSERT INTO team (id, name, short_name) VALUES"
            " (1, 'Arsenal', 'ARS'), (2, 'Chelsea', 'CHE')"
        )
        db.execute(
            "INSERT INTO fixture (id, gameweek_id, team_h_id, team_a_id, kickoff_time,"
            " started, finished_provisional, finished) VALUES"
            " (1, 1, 1, 2, NULL, 0, 0, 0)"
        )
    command.upgrade(alembic_config, "head")
    assert query("SELECT idx FROM sqlite_stat1 WHERE tbl = 'fixture'") == [
        ("ix_fixture_gameweek_id",)
    ]
