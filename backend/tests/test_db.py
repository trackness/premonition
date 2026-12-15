import sqlite3
import threading
import time

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.db import get_engine, get_read_engine
from app.owners.models import Owner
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


def test_a_transaction_that_reads_before_writing_waits_for_another_writer(
    session_factory, settings
):
    other = sqlite3.connect(
        settings.database_path, isolation_level=None, check_same_thread=False
    )
    other.execute("BEGIN IMMEDIATE")
    release = threading.Timer(0.2, other.commit)
    release.start()
    try:
        with session_factory() as session:
            session.scalars(select(Owner)).all()
            session.add(Owner(name="Ada"))
            session.commit()
    finally:
        release.join()
        other.close()
    with session_factory.begin() as session:
        assert session.scalars(select(Owner.name)).all() == ["Ada"]


def test_a_read_session_does_not_wait_for_a_writer(client, settings):
    other = sqlite3.connect(settings.database_path, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    try:
        started = time.monotonic()
        assert client.get("/api/owners").json() == []
        assert time.monotonic() - started < 1
    finally:
        other.close()


def test_a_read_session_refuses_writes(read_engine):
    with (
        pytest.raises(OperationalError, match="readonly database"),
        Session(read_engine) as session,
    ):
        session.add(Owner(name="Ada"))
        session.commit()


def test_an_open_read_session_does_not_block_a_writer(read_engine, session_factory):
    with Session(read_engine) as reader:
        assert reader.scalars(select(Owner)).all() == []
        started = time.monotonic()
        with session_factory.begin() as writer:
            writer.add(Owner(name="Ada"))
        assert time.monotonic() - started < 1
        assert reader.scalars(select(Owner)).all() == []


@pytest.mark.parametrize("name", ["engine", "read_engine"])
def test_the_schema_cannot_call_unsafe_functions(request, name):
    with request.getfixturevalue(name).connect() as connection:
        assert connection.exec_driver_sql("PRAGMA trusted_schema").scalar_one() == 0
