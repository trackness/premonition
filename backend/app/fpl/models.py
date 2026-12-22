from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import JSON, CheckConstraint, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, IntEnumType, enum_type
from app.domain.rules.season_2026_27 import Chip, Position


class SquadSource(StrEnum):
    # The signed-in `my-team`.
    MY_TEAM = "my_team"
    # The public picks, without free transfers, chip inventory or pick prices.
    PUBLIC = "public"


class Team(Base):
    __tablename__ = "team"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    name: Mapped[str]
    short_name: Mapped[str]


class Gameweek(Base):
    __tablename__ = "gameweek"
    __table_args__ = (CheckConstraint("id BETWEEN 1 AND 38", name="range"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    name: Mapped[str]
    deadline_time: Mapped[datetime]
    is_current: Mapped[bool]
    is_next: Mapped[bool]
    finished: Mapped[bool]
    data_checked: Mapped[bool]


class Player(Base):
    __tablename__ = "player"
    __table_args__ = (CheckConstraint("position BETWEEN 1 AND 4", name="position"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    team_id: Mapped[int] = mapped_column(ForeignKey("team.id"), index=True)
    position: Mapped[Position] = mapped_column(IntEnumType(Position))
    web_name: Mapped[str]
    # Tenths of a million.
    now_cost: Mapped[int]
    status: Mapped[str] = mapped_column(String(1))
    news: Mapped[str]
    news_added: Mapped[datetime | None]
    yellow_cards: Mapped[int]


class Fixture(Base):
    __tablename__ = "fixture"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    # Null while the fixture has no gameweek.
    gameweek_id: Mapped[int | None] = mapped_column(
        ForeignKey("gameweek.id"), index=True
    )
    team_h_id: Mapped[int] = mapped_column(ForeignKey("team.id"))
    team_a_id: Mapped[int] = mapped_column(ForeignKey("team.id"))
    kickoff_time: Mapped[datetime | None]
    started: Mapped[bool]
    finished_provisional: Mapped[bool]
    finished: Mapped[bool]


class SquadSnapshot(Base):
    __tablename__ = "squad_snapshot"
    __table_args__ = (
        CheckConstraint("free_transfers BETWEEN 0 AND 5", name="free_transfers"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    entry_id: Mapped[int] = mapped_column(index=True)
    gameweek_id: Mapped[int] = mapped_column(ForeignKey("gameweek.id"))
    fetched_at: Mapped[datetime]
    # Tenths of a million.
    bank: Mapped[int | None]
    # Can be unknown on a signed-in squad too.
    free_transfers: Mapped[int | None]
    active_chip: Mapped[Chip | None] = mapped_column(enum_type(Chip, "active_chip"))
    # Per pick: element, slot, purchase_price, selling_price, is_captain, is_vice_captain.
    picks: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    pre_fh_picks: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSON(none_as_null=True)
    )
    # Chip inventory per half of the season.
    chips: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    state_hash: Mapped[str] = mapped_column(String(64))
    source: Mapped[SquadSource] = mapped_column(enum_type(SquadSource, "source"))


class PlayerPoints(Base):
    __tablename__ = "player_points"

    player_id: Mapped[int] = mapped_column(ForeignKey("player.id"), primary_key=True)
    gameweek_id: Mapped[int] = mapped_column(
        ForeignKey("gameweek.id"), primary_key=True
    )
    total_points: Mapped[int]


class SetPieceNote(Base):
    __tablename__ = "set_piece_note"

    id: Mapped[int] = mapped_column(primary_key=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("team.id"))
    info_message: Mapped[str]
    source_link: Mapped[str]
    external_link: Mapped[bool]
