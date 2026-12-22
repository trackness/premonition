import sqlite3
import threading
import time
from collections.abc import Generator
from datetime import UTC, datetime
from unittest.mock import ANY

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from sqlalchemy.pool import QueuePool

from app.db import get_read_engine, get_read_session, get_session
from app.fpl.models import Gameweek


@pytest.fixture
def read_engine(app, settings):
    with get_read_engine(settings) as engine:
        yield engine


def add_gameweek(session: Session, id: int = 1, name: str = "Gameweek 1") -> Gameweek:
    gameweek = Gameweek(
        id=id,
        name=name,
        deadline_time=datetime(2026, 8, 15, 17, 30, tzinfo=UTC),
        is_current=False,
        is_next=False,
        finished=False,
        data_checked=False,
    )
    session.add(gameweek)
    return gameweek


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
            session.scalars(select(Gameweek)).all()
            add_gameweek(session)
            session.commit()
    finally:
        release.join()
        other.close()
    with session_factory.begin() as session:
        assert session.scalars(select(Gameweek.name)).all() == ["Gameweek 1"]


def test_a_read_session_does_not_wait_for_a_writer(client, settings):
    other = sqlite3.connect(settings.database_path, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    try:
        started = time.monotonic()
        assert client.get("/api/fpl/gameweeks").json() == {
            "state": "not_synced",
            "items": [],
            "fetched_at": None,
            "stale": ANY,
        }
        assert time.monotonic() - started < 1
    finally:
        other.close()


def test_a_read_session_refuses_writes(read_engine):
    with (
        pytest.raises(OperationalError, match="readonly database"),
        Session(read_engine) as session,
    ):
        add_gameweek(session)
        session.commit()


def test_an_open_read_session_does_not_block_a_writer(read_engine, session_factory):
    with Session(read_engine) as reader:
        assert reader.scalars(select(Gameweek)).all() == []
        started = time.monotonic()
        with session_factory.begin() as writer:
            add_gameweek(writer)
        assert time.monotonic() - started < 1
        assert reader.scalars(select(Gameweek)).all() == []


def test_objects_stay_readable_after_their_transaction_commits(session_factory):
    with session_factory.begin() as session:
        gameweek = add_gameweek(session)
    assert gameweek.name == "Gameweek 1"


def test_a_request_session_closes_after_the_request(session_factory):
    sessions = get_session(session_factory)
    assert isinstance(sessions, Generator)
    session = next(sessions)
    session.execute(select(1))
    sessions.close()
    assert not session.in_transaction()


def test_a_read_session_closes_after_the_request(read_engine):
    sessions = get_read_session(read_engine)
    assert isinstance(sessions, Generator)
    session = next(sessions)
    session.execute(select(1))
    sessions.close()
    assert not session.in_transaction()


def test_the_read_engine_closes_its_connections_at_shutdown(app, settings):
    with get_read_engine(settings) as engine:
        pool = engine.pool
        assert isinstance(pool, QueuePool)
        engine.connect().close()
    assert pool.checkedin() == 0


def test_the_read_engine_pool_is_named_read(read_engine):
    assert read_engine.pool.logging_name == "read"
