from typing import Any, Literal

from alembic import context
from alembic.util import CommandError
from sqlalchemy import event

import app.auth.models
import app.automation.models
import app.calibration.models
import app.execution.models
import app.fpl.models
import app.leagues.models
import app.notifications.models
import app.projections.models
import app.solver.models
import app.sync.models  # noqa: F401
from app.db import Base, IntEnumType, get_engine
from app.logging import configure_logging
from app.settings import get_settings


def check_foreign_keys(ctx: Any, step: Any, heads: Any, run_args: Any) -> None:
    """Fail if any row points at nothing, which rolls the migration back."""
    rows = ctx.connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
    if rows:
        raise CommandError(f"broken foreign keys after {step.up_revision_id}: {rows}")


def render_item(type_: str, obj: Any, autogen_context: Any) -> str | Literal[False]:
    """Render an integer enum column by its storage type, so a revision never imports a season's enum."""
    if type_ == "type" and isinstance(obj, IntEnumType):
        return f"sa.{obj.impl_instance!r}"
    return False


if context.is_offline_mode():
    raise CommandError(
        "offline (--sql) mode is not supported: SQLite batch migrations read the live schema"
    )

settings = get_settings()
configure_logging(settings.log_level)

with get_engine(settings) as engine:
    # Batch mode recreates a table by dropping the old one, which, with enforcement on,
    # deletes or rejects the rows that refer to it. Only this engine has it off.
    @event.listens_for(engine, "connect")
    def foreign_keys_off(dbapi_connection: Any, connection_record: Any) -> None:
        dbapi_connection.execute("PRAGMA foreign_keys=OFF")

    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=Base.metadata,
            render_as_batch=True,
            transactional_ddl=True,
            on_version_apply=check_foreign_keys,
            render_item=render_item,
        )
        with context.begin_transaction():
            context.run_migrations()
            # SQLite's advice after a schema change. 0x10000 examines every table:
            # this new connection has no query history to choose them by.
            connection.exec_driver_sql("PRAGMA optimize=0x10002")
