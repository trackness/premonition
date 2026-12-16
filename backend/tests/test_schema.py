import pytest
from sqlalchemy import Integer, text
from sqlalchemy.exc import IntegrityError

from app.fpl.models import Player, SquadSnapshot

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
