from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import Engine, Integer, func, inspect, select, text
from sqlalchemy.exc import IntegrityError

import app.auth.models
import app.automation.models
import app.calibration.models
import app.execution.models
import app.fpl.models
import app.notifications.models
import app.projections.models
import app.solver.models
import app.sync.models  # noqa: F401
from app.db import Base, get_engine
from app.domain.rules.season_2026_27 import Position
from app.fpl.models import Gameweek, Player, SquadSnapshot, Team
from app.settings import Settings

TABLES = {
    "vault_key",
    "fpl_credential",
    "team",
    "gameweek",
    "player",
    "fixture",
    "squad_snapshot",
    "league",
    "rival",
    "player_projection",
    "leak_override",
    "solve_run",
    "execution_audit",
    "scheduled_rule",
    "auto_apply_policy",
    "notification_sink",
    "notification_delivery",
    "calibration_entry",
    "collector_snapshot",
}


@pytest.fixture
def model_engine(tmp_path):
    """An engine on a database built from the models alone, without migrations."""
    with get_engine(Settings(database_path=tmp_path / "models.db")) as engine:
        Base.metadata.create_all(engine)
        yield engine


def describe(engine: Engine) -> dict[str, Any]:
    """Every table's columns, keys, constraints and indexes, as SQLite reports them."""
    inspector = inspect(engine)
    return {
        table: {
            "columns": [
                (
                    column["name"],
                    str(column["type"]),
                    column["nullable"],
                    column["default"],
                )
                for column in inspector.get_columns(table)
            ],
            "primary_key": inspector.get_pk_constraint(table)["constrained_columns"],
            "foreign_keys": sorted(
                (
                    key["constrained_columns"],
                    key["referred_table"],
                    key["referred_columns"],
                    key["options"].get("ondelete"),
                    key["name"],
                )
                for key in inspector.get_foreign_keys(table)
            ),
            "unique": sorted(
                (unique["name"], unique["column_names"])
                for unique in inspector.get_unique_constraints(table)
            ),
            "checks": sorted(
                (check["name"], " ".join(check["sqltext"].split()))
                for check in inspector.get_check_constraints(table)
            ),
            "indexes": sorted(
                (index["name"], index["column_names"], index["unique"])
                for index in inspector.get_indexes(table)
            ),
        }
        for table in inspector.get_table_names()
        if table != "alembic_version"
    }


def test_head_builds_the_schema_the_models_declare(engine, model_engine):
    assert describe(engine) == describe(model_engine)


def test_unique_constraints_are_named_after_all_their_columns(model_engine):
    inspector = inspect(model_engine)
    names = {
        table: {unique["name"] for unique in inspector.get_unique_constraints(table)}
        for table in ("execution_audit", "rival", "player_projection")
    }

    assert names == {
        "execution_audit": {"uq_execution_audit_idempotency_key"},
        "rival": {"uq_rival_league_id_entry_id"},
        "player_projection": {"uq_player_projection_player_id_gameweek_id_source"},
    }


def test_head_creates_the_core_tables(engine):
    with engine.connect() as connection:
        names = set(
            connection.scalars(
                text(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                    " AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\'"
                )
            )
        )

    assert names - {"alembic_version"} == TABLES


def test_singletons_refuse_a_second_row(engine):
    with pytest.raises(IntegrityError), engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO vault_key (id, key_fingerprint, created_at)"
                " VALUES (2, 'abc', '2026-08-01T00:00:00+00:00')"
            )
        )


def test_free_transfers_stay_within_zero_to_five(engine):
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO gameweek (id, name, deadline_time, is_current, is_next,"
                " finished, data_checked) VALUES (1, 'Gameweek 1',"
                " '2026-08-01T00:00:00+00:00', 0, 0, 0, 0)"
            )
        )
    with pytest.raises(IntegrityError), engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO squad_snapshot (entry_id, gameweek_id, fetched_at, bank,"
                " free_transfers, picks, chips, state_hash) VALUES (1, 1,"
                " '2026-08-01T00:00:00+00:00', 0, 6, '[]', '{}', 'h')"
            )
        )


def test_money_columns_are_integers():
    assert isinstance(Player.__table__.c.now_cost.type, Integer)
    assert isinstance(SquadSnapshot.__table__.c.bank.type, Integer)


def test_a_none_json_value_is_stored_as_sql_null(session_factory):
    now = datetime(2026, 8, 1, tzinfo=UTC)
    with session_factory.begin() as session:
        session.add(
            Gameweek(
                id=1,
                name="Gameweek 1",
                deadline_time=now,
                is_current=False,
                is_next=False,
                finished=False,
                data_checked=False,
            )
        )
        session.flush()
        session.add(
            SquadSnapshot(
                entry_id=1,
                gameweek_id=1,
                fetched_at=now,
                bank=0,
                free_transfers=1,
                picks=[],
                pre_fh_picks=None,
                chips={},
                state_hash="h",
            )
        )
        session.flush()
        unset = session.scalar(
            select(func.count()).where(SquadSnapshot.pre_fh_picks.is_(None))
        )

    assert unset == 1


def test_player_positions_load_as_the_position_enum(session_factory):
    with session_factory.begin() as session:
        session.add(Team(id=1, name="Arsenal", short_name="ARS"))
        session.flush()
        session.add(
            Player(
                id=1,
                team_id=1,
                position=3,
                web_name="Saka",
                now_cost=100,
                status="a",
                news="",
                news_added=None,
                yellow_cards=0,
            )
        )
    with session_factory() as session:
        player = session.get_one(Player, 1)
    assert player.position is Position.MID
