from datetime import UTC, datetime, tzinfo
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import Column, Integer, MetaData, Table, insert, select
from sqlalchemy.exc import StatementError

from app.db import IntEnumType, UtcDateTime, get_engine, get_read_engine
from app.domain.rules.season_2026_27 import Position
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


@pytest.fixture
def stamp(engine):
    table = Table(
        "stamp",
        MetaData(),
        Column("id", Integer, primary_key=True),
        Column("at", UtcDateTime),
    )
    with engine.begin() as connection:
        table.create(connection)
    yield table
    with engine.begin() as connection:
        table.drop(connection)


def test_utc_datetime_stores_iso_8601_utc_text(engine, stamp):
    london = datetime(2026, 8, 22, 12, 0, tzinfo=ZoneInfo("Europe/London"))
    with engine.begin() as connection:
        connection.execute(insert(stamp).values(id=1, at=london))
        raw = connection.exec_driver_sql("SELECT at FROM stamp").scalar_one()
    assert raw == "2026-08-22T11:00:00+00:00"


class NoOffset(tzinfo):
    def utcoffset(self, dt: datetime | None) -> None:
        return None

    def dst(self, dt: datetime | None) -> None:
        return None

    def tzname(self, dt: datetime | None) -> None:
        return None


@pytest.mark.parametrize(
    "value",
    [datetime(2026, 8, 22, 12, 0), datetime(2026, 8, 22, 12, 0, tzinfo=NoOffset())],
    ids=["naive", "no offset"],
)
def test_utc_datetime_rejects_values_without_an_offset(engine, stamp, value):
    with (
        pytest.raises(StatementError, match="timezone-aware"),
        engine.begin() as connection,
    ):
        connection.execute(insert(stamp).values(id=1, at=value))


def test_utc_datetime_reads_back_aware_utc(engine, stamp):
    london = datetime(2026, 8, 22, 12, 0, tzinfo=ZoneInfo("Europe/London"))
    with engine.begin() as connection:
        connection.execute(
            insert(stamp), [{"id": 1, "at": london}, {"id": 2, "at": None}]
        )
        read = (
            connection.execute(select(stamp.c.at).order_by(stamp.c.id)).scalars().all()
        )
    assert read == [london, None]
    assert read[0].tzinfo == UTC


def test_utc_datetime_reads_a_stored_offset_back_as_utc(engine, stamp):
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO stamp (id, at) VALUES (1, '2026-08-22T12:00:00+01:00')"
        )
        read = connection.execute(select(stamp.c.at)).scalar_one()
    assert read == datetime(2026, 8, 22, 11, 0, tzinfo=UTC)
    assert read.tzinfo == UTC


@pytest.fixture
def ranked(engine):
    table = Table(
        "ranked",
        MetaData(),
        Column("id", Integer, primary_key=True),
        Column("position", IntEnumType(Position)),
    )
    with engine.begin() as connection:
        table.create(connection)
    yield table
    with engine.begin() as connection:
        table.drop(connection)


def test_an_integer_enum_column_loads_its_enum_member(engine, ranked):
    with engine.begin() as connection:
        connection.execute(
            insert(ranked),
            [{"id": 1, "position": Position.MID}, {"id": 2, "position": 3}],
        )
        read = (
            connection.execute(select(ranked.c.position).order_by(ranked.c.id))
            .scalars()
            .all()
        )
        raw = (
            connection.exec_driver_sql("SELECT position FROM ranked ORDER BY id")
            .scalars()
            .all()
        )
    assert [position is Position.MID for position in read] == [True, True]
    assert raw == [3, 3]


def test_an_integer_enum_column_rejects_a_value_outside_its_enum(engine, ranked):
    with (
        pytest.raises(StatementError, match="5 is not a valid Position") as raised,
        engine.begin() as connection,
    ):
        connection.execute(insert(ranked).values(id=1, position=5))
    assert isinstance(raised.value.orig, ValueError)
    with engine.connect() as connection:
        stored = connection.exec_driver_sql("SELECT count(*) FROM ranked").scalar_one()
    assert stored == 0


def test_a_null_integer_enum_column_stays_null(engine, ranked):
    with engine.begin() as connection:
        connection.execute(insert(ranked).values(id=1, position=None))
        read = connection.execute(select(ranked.c.position)).scalar_one()
    assert read is None
