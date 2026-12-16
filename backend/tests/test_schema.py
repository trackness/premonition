from datetime import UTC, datetime

import pytest
from sqlalchemy import Integer, func, select, text
from sqlalchemy.exc import IntegrityError

from app.domain.rules.season_2026_27 import Position
from app.fpl.models import Gameweek, Player, SquadSnapshot, Team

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
