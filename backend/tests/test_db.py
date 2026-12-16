import pytest

from app.db import get_engine, get_read_engine
from app.settings import Settings


@pytest.fixture
def read_engine(app, settings):
    with get_read_engine(settings) as engine:
        yield engine


def test_engine_creates_a_missing_database_directory(tmp_path):
    settings = Settings(database_path=tmp_path / "fresh" / "data" / "app.db")
    with get_engine(settings) as engine:
        engine.connect().close()
    assert settings.database_path.is_file()


def test_the_write_engine_syncs_at_normal_in_write_ahead_log_mode(engine):
    with engine.connect() as connection:
        mode = connection.exec_driver_sql("PRAGMA journal_mode").scalar_one()
        synchronous = connection.exec_driver_sql("PRAGMA synchronous").scalar_one()
    assert (mode, synchronous) == ("wal", 1)


@pytest.mark.parametrize("name", ["engine", "read_engine"])
def test_the_schema_cannot_call_unsafe_functions(request, name):
    with request.getfixturevalue(name).connect() as connection:
        assert connection.exec_driver_sql("PRAGMA trusted_schema").scalar_one() == 0
