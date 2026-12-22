import subprocess
import sys
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from sqlalchemy import Connection, Engine, Integer, func, inspect, select, text
from sqlalchemy.exc import IntegrityError, SAWarning
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import FlushError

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
from app.auth.models import FplCredential
from app.automation.models import AutoApplyMode, RuleAction
from app.db import Base, get_engine, get_session_factory
from app.domain.rules.season_2026_27 import Chip, Position
from app.execution.models import ExecutionAudit, ExecutionOutcome
from app.fpl.models import (
    Fixture,
    Gameweek,
    Player,
    SquadSnapshot,
    SquadSource,
    Team,
)
from app.leagues.models import League, LeagueType
from app.notifications.models import Severity, SinkKind
from app.projections.models import LeakKind, LeakSource, ProjectionSource
from app.settings import Settings
from app.solver.models import SolveRun, SolveStatus
from app.sync.models import CollectorStatus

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
    "player_points",
    "set_piece_note",
}


T = "2026-08-01T00:00:00+00:00"


# A minimal valid row of each table.
ROWS: dict[str, dict[str, Any]] = {
    "vault_key": {"id": 1, "key_fingerprint": "abc", "created_at": T},
    "fpl_credential": {"id": 1, "updated_at": T},
    "team": {"id": 1, "name": "Arsenal", "short_name": "ARS"},
    "gameweek": {
        "id": 1,
        "name": "Gameweek 1",
        "deadline_time": T,
        "is_current": 0,
        "is_next": 0,
        "finished": 0,
        "data_checked": 0,
    },
    "player": {
        "id": 1,
        "team_id": 1,
        "position": 3,
        "web_name": "Saka",
        "now_cost": 100,
        "status": "a",
        "news": "",
        "yellow_cards": 0,
    },
    "fixture": {
        "id": 1,
        "team_h_id": 1,
        "team_a_id": 2,
        "started": 0,
        "finished_provisional": 0,
        "finished": 0,
    },
    "squad_snapshot": {
        "entry_id": 1,
        "gameweek_id": 1,
        "fetched_at": T,
        "bank": 0,
        "free_transfers": 1,
        "picks": "[]",
        "chips": "{}",
        "state_hash": "h",
        "source": "my_team",
    },
    "league": {"id": 1, "name": "Overall", "league_type": "classic", "selected": 0},
    "rival": {
        "league_id": 1,
        "entry_id": 7,
        "player_name": "Ada",
        "entry_name": "Ada XI",
        "rank": 1,
        "total": 0,
        "event_total": 0,
        "pinned": 0,
        "chips_used": "[]",
        "fetched_at": T,
    },
    "player_projection": {
        "player_id": 1,
        "gameweek_id": 1,
        "source": "internal",
        "p_zero": 0.1,
        "p_one_to_59": 0.2,
        "p_sixty_plus": 0.7,
        "expected_minutes": 70,
        "expected_points": 5.5,
        "components": "{}",
        "computed_at": T,
    },
    "leak_override": {
        "player_id": 1,
        "gameweek_id": 1,
        "kind": "starts",
        "minutes": 85,
        "source": "quick_bar",
        "created_at": T,
    },
    "solve_run": {"status": "queued", "params": "{}", "created_at": T},
    "execution_audit": {
        "idempotency_key": "k",
        "gameweek_id": 1,
        "dry_run": 1,
        "expected_state_hash": "h",
        "outcome": "dry_run",
        "created_at": T,
    },
    "scheduled_rule": {"offset_minutes": 30, "action": "sync", "enabled": 1},
    "auto_apply_policy": {"id": 1},
    "notification_sink": {
        "kind": "ntfys",
        "host": "ntfy.example.com",
        "topic": "premonition",
        "min_severity": "INFO",
        "enabled": 1,
    },
    "notification_delivery": {
        "sink_id": 1,
        "severity": "INFO",
        "title": "Deadline",
        "sent_at": T,
        "success": 1,
    },
    "calibration_entry": {
        "gameweek_id": 1,
        "projected_points": 60.5,
        "actual_points": 58,
        "rmse": 2.5,
        "regret": 1.5,
        "recorded_at": T,
    },
    "collector_snapshot": {"name": "fpl", "status": "ok"},
    "player_points": {"player_id": 1, "gameweek_id": 1, "total_points": 2},
    "set_piece_note": {
        "team_id": 1,
        "info_message": "Check back for additional notes soon",
        "source_link": "",
        "external_link": 1,
    },
}


def insert(connection: Connection, table: str, **overrides: Any) -> None:
    """Insert the table's minimal row with `overrides` applied."""
    row = ROWS[table] | overrides
    columns = ", ".join(row)
    values = ", ".join(f":{column}" for column in row)
    connection.execute(text(f"INSERT INTO {table} ({columns}) VALUES ({values})"), row)


@pytest.fixture
def model_engine(tmp_path):
    """An engine on a database built from the models alone, without migrations."""
    with get_engine(Settings(database_path=tmp_path / "models.db")) as engine:
        Base.metadata.create_all(engine)
        yield engine


@pytest.fixture
def parents(model_engine):
    """The rows other tables' minimal rows refer to."""
    with model_engine.begin() as connection:
        insert(connection, "team")
        insert(connection, "team", id=2, name="Chelsea", short_name="CHE")
        insert(connection, "gameweek")
        insert(connection, "player")
        insert(connection, "league")
        insert(connection, "notification_sink")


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


def test_a_downgrade_to_the_core_schema_keeps_the_rows_it_can_hold(
    alembic_config, settings, server_env
):
    core = "6f34827a8379"
    # The values the minimal rows leave out, in the core columns and the later ones.
    filled: dict[str, dict[str, Any]] = {
        "fpl_credential": {"lapsed_at": T, "cleared_league_name": "Work League"},
        "league": {"member_count": 8, "entry_rank": 3},
        "squad_snapshot": {
            "bank": 15,
            "free_transfers": 2,
            "active_chip": next(iter(Chip)).value,
            "picks": '[{"element": 1}]',
            "pre_fh_picks": '[{"element": 2}]',
            "chips": '{"1": []}',
        },
    }
    command.upgrade(alembic_config, core)

    with get_engine(settings) as engine:
        schema = describe(engine)

        def rows() -> dict[str, list[tuple[Any, ...]]]:
            with engine.connect() as connection:
                found = {}
                for table, described in schema.items():
                    columns = ", ".join(column[0] for column in described["columns"])
                    query = text(f"SELECT {columns} FROM {table} ORDER BY rowid")
                    found[table] = [tuple(row) for row in connection.execute(query)]
                return found

        command.upgrade(alembic_config, "head")
        with engine.begin() as connection:
            insert(connection, "team", id=2, name="Chelsea", short_name="CHE")
            for table in ROWS:
                insert(connection, table, **filled.get(table, {}))
        stored = rows()

        downgrade = subprocess.run(
            [sys.executable, "-m", "alembic", "-q", "downgrade", core],
            cwd=Path(__file__).parents[1],
            env=server_env(),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

        assert downgrade.returncode == 0, downgrade.stderr
        assert describe(engine) == schema
        assert rows() == stored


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


def test_head_creates_exactly_the_listed_tables(engine):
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


@pytest.mark.parametrize("table", ["vault_key", "fpl_credential", "auto_apply_policy"])
@pytest.mark.parametrize("row_id", [2, -1])
def test_singletons_refuse_a_second_row(model_engine, table, row_id):
    with (
        pytest.raises(IntegrityError, match="CHECK constraint failed"),
        model_engine.begin() as connection,
    ):
        insert(connection, table, id=row_id)


def test_gameweeks_are_numbered_one_to_thirty_eight(model_engine):
    for refused in (0, 39):
        with (
            pytest.raises(IntegrityError, match="CHECK constraint failed"),
            model_engine.begin() as connection,
        ):
            insert(connection, "gameweek", id=refused)
    with model_engine.begin() as connection:
        insert(connection, "gameweek", id=1)
        insert(connection, "gameweek", id=38)


def test_player_positions_are_one_to_four(model_engine, parents):
    for refused in (0, 5):
        with (
            pytest.raises(IntegrityError, match="CHECK constraint failed"),
            model_engine.begin() as connection,
        ):
            insert(connection, "player", id=2, position=refused)
    with model_engine.begin() as connection:
        insert(connection, "player", id=2, position=1)
        insert(connection, "player", id=3, position=4)


def test_scheduled_rules_run_after_a_positive_offset(model_engine):
    for refused in (0, -5):
        with (
            pytest.raises(IntegrityError, match="CHECK constraint failed"),
            model_engine.begin() as connection,
        ):
            insert(connection, "scheduled_rule", offset_minutes=refused)
    with model_engine.begin() as connection:
        insert(connection, "scheduled_rule", offset_minutes=1)


def test_the_auto_apply_window_closes_after_it_opens(model_engine):
    for start, end in ((121, 2), (120, 1), (10, 10)):
        with (
            pytest.raises(IntegrityError, match="CHECK constraint failed"),
            model_engine.begin() as connection,
        ):
            insert(
                connection,
                "auto_apply_policy",
                window_start_minutes=start,
                window_end_minutes=end,
            )
    for start, end in ((120, 2), (3, 2)):
        with model_engine.connect() as connection:
            insert(
                connection,
                "auto_apply_policy",
                window_start_minutes=start,
                window_end_minutes=end,
            )
            connection.rollback()


def test_auto_apply_allows_zero_to_three_hits(model_engine):
    for refused in (-1, 4):
        with (
            pytest.raises(IntegrityError, match="CHECK constraint failed"),
            model_engine.begin() as connection,
        ):
            insert(connection, "auto_apply_policy", max_hits=refused)
    for accepted in (0, 3):
        with model_engine.connect() as connection:
            insert(connection, "auto_apply_policy", max_hits=accepted)
            connection.rollback()


def test_leak_overrides_set_85_12_or_0_minutes(model_engine, parents):
    with (
        pytest.raises(IntegrityError, match="CHECK constraint failed"),
        model_engine.begin() as connection,
    ):
        insert(connection, "leak_override", minutes=13)
    with model_engine.begin() as connection:
        for accepted in (85, 12, 0):
            insert(connection, "leak_override", minutes=accepted)


@pytest.mark.parametrize("free_transfers", [-1, 6])
def test_free_transfers_stay_within_zero_to_five(model_engine, parents, free_transfers):
    with (
        pytest.raises(IntegrityError, match="CHECK constraint failed"),
        model_engine.begin() as connection,
    ):
        insert(connection, "squad_snapshot", free_transfers=free_transfers)


@pytest.mark.parametrize(
    ("table", "column", "enum"),
    [
        ("auto_apply_policy", "mode", AutoApplyMode),
        ("collector_snapshot", "status", CollectorStatus),
        ("execution_audit", "outcome", ExecutionOutcome),
        ("league", "league_type", LeagueType),
        ("leak_override", "kind", LeakKind),
        ("leak_override", "source", LeakSource),
        ("notification_delivery", "severity", Severity),
        ("notification_sink", "kind", SinkKind),
        ("notification_sink", "min_severity", Severity),
        ("player_projection", "source", ProjectionSource),
        ("scheduled_rule", "action", RuleAction),
        ("solve_run", "status", SolveStatus),
        ("squad_snapshot", "active_chip", Chip),
        ("squad_snapshot", "source", SquadSource),
    ],
)
def test_enum_columns_accept_exactly_their_values(
    model_engine, parents, table, column, enum
):
    columns = inspect(model_engine).get_columns(table)
    assert column in {found["name"] for found in columns}
    # Each write starts from an empty table: the parents hold a league with the
    # minimal row's id.
    empty = text(f"DELETE FROM {table}")
    for member in enum:
        with model_engine.connect() as connection:
            connection.execute(empty)
            insert(connection, table, **{column: member.value})
            connection.rollback()
    with model_engine.connect() as connection:
        connection.execute(empty)
        with pytest.raises(IntegrityError, match="CHECK constraint failed"):
            insert(connection, table, **{column: "bogus"})


def test_natural_keys_are_unique(model_engine, parents):
    keyed = ("execution_audit", "rival", "player_projection", "player_points")
    for table in keyed:
        assert inspect(model_engine).has_table(table)
    with model_engine.begin() as connection:
        for table in keyed:
            insert(connection, table)
    for table in keyed:
        with (
            pytest.raises(IntegrityError, match="UNIQUE constraint failed"),
            model_engine.begin() as connection,
        ):
            insert(connection, table)
    with model_engine.begin() as connection:
        insert(connection, "rival", entry_id=8)


@pytest.mark.parametrize(
    ("table", "column"),
    [
        ("auto_apply_policy", "armed_chip_gameweek_id"),
        ("calibration_entry", "gameweek_id"),
        ("execution_audit", "gameweek_id"),
        ("fixture", "gameweek_id"),
        ("fixture", "team_a_id"),
        ("fixture", "team_h_id"),
        ("leak_override", "gameweek_id"),
        ("leak_override", "player_id"),
        ("notification_delivery", "sink_id"),
        ("player", "team_id"),
        ("player_points", "gameweek_id"),
        ("player_points", "player_id"),
        ("player_projection", "gameweek_id"),
        ("player_projection", "player_id"),
        ("rival", "league_id"),
        ("set_piece_note", "team_id"),
        ("squad_snapshot", "gameweek_id"),
    ],
)
def test_a_reference_to_a_missing_row_is_refused(model_engine, parents, table, column):
    assert inspect(model_engine).has_table(table)
    with (
        pytest.raises(IntegrityError, match="FOREIGN KEY constraint failed"),
        model_engine.begin() as connection,
    ):
        # The parents hold a player with the minimal row's id.
        connection.execute(text(f"DELETE FROM {table}"))
        insert(connection, table, **{column: 99})


def test_deleting_a_parent_deletes_its_children(model_engine, parents):
    with model_engine.begin() as connection:
        insert(connection, "rival")
        insert(connection, "notification_delivery")
    with model_engine.begin() as connection:
        connection.execute(text("DELETE FROM league WHERE id = 1"))
        connection.execute(text("DELETE FROM notification_sink WHERE id = 1"))
    with model_engine.connect() as connection:
        rivals = connection.scalar(text("SELECT count(*) FROM rival"))
        deliveries = connection.scalar(
            text("SELECT count(*) FROM notification_delivery")
        )

    assert (rivals, deliveries) == (0, 0)


def test_a_new_auto_apply_policy_starts_dry_run_and_disarmed(model_engine):
    with model_engine.begin() as connection:
        insert(connection, "auto_apply_policy")
        policy = connection.execute(
            text(
                "SELECT mode, window_start_minutes, window_end_minutes, max_hits,"
                " min_gain, kill_switch FROM auto_apply_policy"
            )
        ).one()

    assert tuple(policy) == ("dry_run_only", 120, 2, 0, 0.0, 0)


def test_only_these_columns_accept_null(model_engine):
    inspector = inspect(model_engine)
    nullable = {
        (table, column["name"])
        for table in inspector.get_table_names()
        for column in inspector.get_columns(table)
        if column["nullable"]
    }

    assert nullable == {
        ("auto_apply_policy", "armed_chip_gameweek_id"),
        ("collector_snapshot", "detail"),
        ("collector_snapshot", "expires_at"),
        ("collector_snapshot", "fetched_at"),
        ("execution_audit", "detail"),
        ("execution_audit", "my_team_payload"),
        ("execution_audit", "remote_user"),
        ("execution_audit", "transfers_payload"),
        ("fixture", "gameweek_id"),
        ("fixture", "kickoff_time"),
        ("fpl_credential", "access_token"),
        ("fpl_credential", "cleared_league_name"),
        ("fpl_credential", "entry_id"),
        ("fpl_credential", "expires_at"),
        ("fpl_credential", "lapsed_at"),
        ("fpl_credential", "oidc_authority"),
        ("fpl_credential", "oidc_client_id"),
        ("fpl_credential", "refresh_token"),
        ("league", "entry_rank"),
        ("league", "member_count"),
        ("notification_delivery", "error"),
        ("notification_sink", "secret"),
        ("player", "news_added"),
        ("solve_run", "completed_at"),
        ("solve_run", "error"),
        ("solve_run", "result"),
        ("solve_run", "started_at"),
        ("squad_snapshot", "active_chip"),
        ("squad_snapshot", "bank"),
        ("squad_snapshot", "chips"),
        ("squad_snapshot", "free_transfers"),
        ("squad_snapshot", "pre_fh_picks"),
    }


@pytest.mark.parametrize("model", [Team, Gameweek, Player, Fixture, League])
def test_a_row_without_its_fpl_id_is_refused(model_engine, parents, model):
    row = {
        column: datetime.fromisoformat(value) if value == T else value
        for column, value in ROWS[model.__tablename__].items()
        if column != "id"
    }
    with Session(model_engine) as session:
        session.add(model(**row))
        with (
            pytest.warns(SAWarning, match="no explicit value is passed"),
            pytest.raises(FlushError, match="NULL identity key"),
        ):
            session.flush()


def test_money_columns_are_integers():
    assert isinstance(Player.__table__.c.now_cost.type, Integer)
    assert isinstance(SquadSnapshot.__table__.c.bank.type, Integer)


NOW = datetime(2026, 8, 1, tzinfo=UTC)
AUDIT = {
    "idempotency_key": "k",
    "gameweek_id": 1,
    "dry_run": True,
    "expected_state_hash": "h",
    "outcome": ExecutionOutcome.DRY_RUN,
    "created_at": NOW,
}


@pytest.mark.parametrize(
    ("column", "row"),
    [
        (
            SquadSnapshot.pre_fh_picks,
            {
                "entry_id": 1,
                "gameweek_id": 1,
                "fetched_at": NOW,
                "bank": 0,
                "free_transfers": 1,
                "picks": [],
                "chips": {},
                "state_hash": "h",
                "source": "my_team",
            },
        ),
        (
            SquadSnapshot.chips,
            {
                "entry_id": 1,
                "gameweek_id": 1,
                "fetched_at": NOW,
                "bank": 0,
                "free_transfers": 1,
                "picks": [],
                "state_hash": "h",
                "source": "my_team",
            },
        ),
        (
            SolveRun.result,
            {"status": SolveStatus.QUEUED, "params": {}, "created_at": NOW},
        ),
        (ExecutionAudit.transfers_payload, AUDIT),
        (ExecutionAudit.my_team_payload, AUDIT),
    ],
    ids=[
        "squad_snapshot.pre_fh_picks",
        "squad_snapshot.chips",
        "solve_run.result",
        "execution_audit.transfers_payload",
        "execution_audit.my_team_payload",
    ],
)
def test_a_none_json_value_is_stored_as_sql_null(model_engine, parents, column, row):
    with get_session_factory(model_engine).begin() as session:
        instance = column.class_()
        for name, value in (row | {column.key: None}).items():
            setattr(instance, name, value)
        session.add(instance)
        session.flush()
        unset = session.scalar(select(func.count()).where(column.is_(None)))

    assert unset == 1


@pytest.mark.parametrize(
    ("table", "rows"),
    [
        ("fpl_credential", [{"lapsed_at": T}]),
        ("fpl_credential", [{"cleared_league_name": "Work League"}]),
        ("league", [{"member_count": 1362189, "entry_rank": 94035}]),
        (
            "player_points",
            [
                {"player_id": 1, "gameweek_id": 1, "total_points": -4},
                {"player_id": 1, "gameweek_id": 2, "total_points": 13},
            ],
        ),
        (
            "set_piece_note",
            [
                {
                    "team_id": 1,
                    "info_message": "Check back for additional notes soon",
                    "source_link": "",
                    "external_link": 1,
                },
                {
                    "team_id": 1,
                    "info_message": "Saka takes corners",
                    "source_link": "https://example.test/notes/1",
                    "external_link": 0,
                },
            ],
        ),
        (
            "squad_snapshot",
            [{"source": "public", "bank": None, "free_transfers": None, "chips": None}],
        ),
        ("squad_snapshot", [{"source": "my_team", "free_transfers": None}]),
    ],
    ids=[
        "when the sign-in lapsed",
        "the cleared league's name",
        "league size and rank",
        "gameweek points",
        "set-piece notes",
        "public squad",
        "unknown free transfers",
    ],
)
def test_head_can_hold(engine, table, rows):
    schema = inspect(engine)
    assert schema.has_table(table)
    found = schema.get_columns(table)
    columns = {column["name"] for column in found}
    assert set(rows[0]) <= columns
    unknown = {name for row in rows for name, value in row.items() if value is None}
    assert unknown <= {column["name"] for column in found if column["nullable"]}
    # Of FPL's live stats, only the points are kept.
    if table == "player_points":
        assert columns == set(rows[0])

    with engine.begin() as connection:
        insert(connection, "team")
        insert(connection, "gameweek")
        insert(connection, "gameweek", id=2)
        insert(connection, "player")
        for row in rows:
            insert(connection, table, **row)
        stored = connection.execute(
            text(f"SELECT {', '.join(rows[0])} FROM {table} ORDER BY rowid")
        )

        assert [found._asdict() for found in stored] == rows


def test_the_sign_in_lapse_time_loads_as_an_aware_utc_datetime(session_factory):
    lapsed = datetime(2026, 8, 1, 2, 30, tzinfo=timezone(timedelta(hours=2)))
    with session_factory.begin() as session:
        session.add(FplCredential(id=1, updated_at=NOW, lapsed_at=lapsed))
    with session_factory() as session:
        lapsed_at = session.get_one(FplCredential, 1).lapsed_at

    assert lapsed_at == datetime(2026, 8, 1, 0, 30, tzinfo=UTC)
    assert lapsed_at.tzinfo == UTC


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
