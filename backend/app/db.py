from collections.abc import Generator, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from enum import IntEnum, StrEnum
from typing import Annotated, Any, ClassVar

from fastapi import Depends
from sqlalchemy import (
    URL,
    Connection,
    Dialect,
    Engine,
    Enum,
    Integer,
    MetaData,
    String,
    TypeDecorator,
    create_engine,
    event,
)
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.settings import SettingsDep


class UtcDateTime(TypeDecorator[datetime]):
    """A timezone-aware datetime stored as ISO 8601 text in UTC."""

    impl = String
    cache_ok = True

    def process_bind_param(
        self, value: datetime | None, dialect: Dialect
    ) -> str | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("UtcDateTime needs a timezone-aware datetime")
        return value.astimezone(UTC).isoformat()

    def process_result_value(
        self, value: str | None, dialect: Dialect
    ) -> datetime | None:
        return None if value is None else datetime.fromisoformat(value).astimezone(UTC)


class IntEnumType[E: IntEnum](TypeDecorator[E]):
    """An integer column holding values of `enum_class`, which loads as its members.

    Writing a value outside the enum raises `ValueError`; null stays null.
    """

    impl = Integer
    cache_ok = True

    def __init__(self, enum_class: type[E]) -> None:
        super().__init__()
        self.enum_class = enum_class

    def process_bind_param(self, value: E | None, dialect: Dialect) -> int | None:
        return None if value is None else int(self.enum_class(value))

    def process_result_value(self, value: int | None, dialect: Dialect) -> E | None:
        return None if value is None else self.enum_class(value)


def enum_type(enum_class: type[StrEnum], name: str) -> Enum:
    """A string column holding the enum's values, guarded by a CHECK constraint named `name`."""
    return Enum(
        enum_class,
        native_enum=False,
        create_constraint=False,
        values_callable=lambda members: [member.value for member in members],
        name=name,
    )


class Base(DeclarativeBase):
    type_annotation_map: ClassVar[dict[Any, Any]] = {datetime: UtcDateTime}

    # SQLAlchemy's documented "Configuring Constraint Naming Conventions" recipe
    # (MetaData.naming_convention). Named constraints let Alembic's batch mode
    # drop or alter them on SQLite.
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(column_0_label)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


@contextmanager
def get_engine(settings: SettingsDep) -> Generator[Engine]:
    settings.database_path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(URL.create("sqlite", database=str(settings.database_path)))

    # SQLAlchemy's recipe for emitting BEGIN itself, as BEGIN IMMEDIATE: a
    # transaction takes the write lock at its start, so one that reads before it
    # writes waits for another writer instead of failing at once with "database is
    # locked". The write-ahead log lets readers and the writer proceed without
    # blocking each other; the mode persists in the database file. In that mode
    # synchronous=NORMAL is SQLite's recommended setting: commits stay atomic and
    # consistent, but the last ones may roll back after a power loss or system crash.
    @event.listens_for(engine, "connect")
    def configure(dbapi_connection: Any, connection_record: Any) -> None:
        dbapi_connection.isolation_level = None
        # A view or trigger cannot call SQL functions not marked as safe.
        dbapi_connection.execute("PRAGMA trusted_schema=OFF")
        dbapi_connection.execute("PRAGMA journal_mode=WAL")
        dbapi_connection.execute("PRAGMA synchronous=NORMAL")
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    @event.listens_for(engine, "begin")
    def begin_immediate(connection: Connection) -> None:
        connection.exec_driver_sql("BEGIN IMMEDIATE")

    try:
        yield engine
    finally:
        engine.dispose()


EngineDep = Annotated[Engine, Depends(get_engine, scope="lifespan")]


@contextmanager
def get_read_engine(settings: SettingsDep) -> Generator[Engine]:
    # In the write engine's pool, reads would queue behind waiting writers.
    engine = create_engine(
        URL.create("sqlite", database=str(settings.database_path)),
        connect_args={"autocommit": False},
        # Names the pool apart from the write engine's in telemetry.
        pool_logging_name="read",
    )

    @event.listens_for(engine, "connect")
    def query_only(dbapi_connection: Any, connection_record: Any) -> None:
        dbapi_connection.execute("PRAGMA trusted_schema=OFF")
        dbapi_connection.execute("PRAGMA query_only=1")

    try:
        yield engine
    finally:
        engine.dispose()


ReadEngineDep = Annotated[Engine, Depends(get_read_engine, scope="lifespan")]


def get_session_factory(engine: EngineDep) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False)


SessionFactoryDep = Annotated[
    sessionmaker[Session], Depends(get_session_factory, scope="lifespan")
]


def get_session(session_factory: SessionFactoryDep) -> Iterator[Session]:
    """Yield a request-scoped session that always closes. It begins no transaction: the code that writes owns `with session.begin():`."""
    with session_factory() as session:
        yield session


SessionDep = Annotated[Session, Depends(get_session)]


def get_read_session(engine: ReadEngineDep) -> Iterator[Session]:
    """Yield a request-scoped session that cannot write and whose reads neither wait for nor block a writer."""
    with Session(engine, expire_on_commit=False) as session:
        yield session


ReadSessionDep = Annotated[Session, Depends(get_read_session)]
