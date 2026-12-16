import sqlite3
import threading
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.fpl.models import Gameweek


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
