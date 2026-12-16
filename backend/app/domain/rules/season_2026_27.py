from collections.abc import Sequence
from dataclasses import dataclass
from enum import IntEnum, StrEnum


class Position(IntEnum):
    GK = 1
    DEF = 2
    MID = 3
    FWD = 4


class Chip(StrEnum):
    WILDCARD = "wildcard"
    FREE_HIT = "freehit"
    BENCH_BOOST = "bboost"
    TRIPLE_CAPTAIN = "3xc"


class ViolationCode(StrEnum):
    SQUAD_SIZE = "squad_size"
    DUPLICATE_PLAYER = "duplicate_player"
    POSITION_QUOTA = "position_quota"
    CLUB_LIMIT = "club_limit"
    STARTER_COUNT = "starter_count"
    GOALKEEPER_COUNT = "goalkeeper_count"
    FORMATION = "formation"
    INVALID_GAMEWEEK = "invalid_gameweek"
    CHIP_UNAVAILABLE = "chip_unavailable"
    ONE_CHIP_PER_GAMEWEEK = "one_chip_per_gameweek"
    FREE_HIT_GAMEWEEK_ONE = "free_hit_gameweek_one"
    CONSECUTIVE_FREE_HIT = "consecutive_free_hit"
    WRONG_GAMEWEEK = "wrong_gameweek"
    CHIP_NOT_ALLOWED = "chip_not_allowed"
    NO_TRANSFERS = "no_transfers"
    INVALID_PRICE = "invalid_price"
    PICK_SLOTS = "pick_slots"
    UNKNOWN_PLAYER = "unknown_player"
    CAPTAINCY = "captaincy"
    CAPTAIN_ON_BENCH = "captain_on_bench"
    SLOT_POSITION = "slot_position"


@dataclass(frozen=True, slots=True)
class Violation:
    code: ViolationCode
    detail: str


@dataclass(frozen=True, slots=True)
class SquadPlayer:
    player_id: int
    position: Position
    club_id: int


SQUAD_SIZE = 15


def validate_squad(players: Sequence[SquadPlayer]) -> tuple[Violation, ...]:
    violations: list[Violation] = []
    if len(players) != SQUAD_SIZE:
        violations.append(
            Violation(
                ViolationCode.SQUAD_SIZE,
                f"expected {SQUAD_SIZE} players, got {len(players)}",
            )
        )
    seen: set[int] = set()
    repeated: set[int] = set()
    for player in players:
        if player.player_id in seen:
            repeated.add(player.player_id)
        seen.add(player.player_id)
    violations.extend(
        Violation(
            ViolationCode.DUPLICATE_PLAYER, f"player {player_id} appears more than once"
        )
        for player_id in sorted(repeated)
    )
    return tuple(violations)
