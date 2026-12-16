from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from enum import IntEnum, StrEnum
from types import MappingProxyType
from typing import Literal
from zoneinfo import ZoneInfo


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
INITIAL_BUDGET = 1000
MAX_PLAYERS_PER_CLUB = 3
SQUAD_QUOTAS: Mapping[Position, int] = MappingProxyType(
    {Position.GK: 2, Position.DEF: 5, Position.MID: 5, Position.FWD: 3}
)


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
    per_club = Counter(player.club_id for player in players)
    violations.extend(
        Violation(
            ViolationCode.CLUB_LIMIT,
            f"club {club_id} supplies {count}, at most {MAX_PLAYERS_PER_CLUB}",
        )
        for club_id, count in sorted(per_club.items())
        if count > MAX_PLAYERS_PER_CLUB
    )
    if len(players) == SQUAD_SIZE:
        per_position = Counter(player.position for player in players)
        violations.extend(
            Violation(
                ViolationCode.POSITION_QUOTA,
                f"{position.name} expected {quota}, got {per_position[position]}",
            )
            for position, quota in SQUAD_QUOTAS.items()
            if per_position[position] != quota
        )
    return tuple(violations)


STARTERS = 11
MIN_OUTFIELD_STARTERS: Mapping[Position, int] = MappingProxyType(
    {Position.DEF: 3, Position.MID: 2, Position.FWD: 1}
)


def validate_starting_xi(positions: Sequence[Position]) -> tuple[Violation, ...]:
    violations: list[Violation] = []
    if len(positions) != STARTERS:
        violations.append(
            Violation(
                ViolationCode.STARTER_COUNT,
                f"expected {STARTERS} starters, got {len(positions)}",
            )
        )
    goalkeepers = sum(1 for position in positions if position == Position.GK)
    if goalkeepers != 1:
        violations.append(
            Violation(
                ViolationCode.GOALKEEPER_COUNT,
                f"expected 1 goalkeeper, got {goalkeepers}",
            )
        )
    per_position = Counter(positions)
    violations.extend(
        Violation(
            ViolationCode.FORMATION,
            f"{position.name} needs at least {minimum}, got {per_position[position]}",
        )
        for position, minimum in MIN_OUTFIELD_STARTERS.items()
        if per_position[position] < minimum
    )
    return tuple(violations)


def within_budget(squad_cost: int, budget: int = INITIAL_BUDGET) -> bool:
    return squad_cost <= budget


def selling_price(purchase_price: int, now_cost: int) -> int:
    if purchase_price <= 0 or now_cost <= 0:
        raise ValueError("prices must be positive")
    if now_cost <= purchase_price:
        return now_cost
    return purchase_price + (now_cost - purchase_price) // 2


MAX_FREE_TRANSFERS = 5
HIT_COST = 4
TRANSFER_CHIPS = frozenset({Chip.WILDCARD, Chip.FREE_HIT})


def _check_transfer_counts(banked: int, transfers: int) -> None:
    if not 0 <= banked <= MAX_FREE_TRANSFERS:
        raise ValueError(f"banked must be between 0 and {MAX_FREE_TRANSFERS}")
    if transfers < 0:
        raise ValueError("transfers must not be negative")


def next_free_transfers(banked: int, transfers: int, chip: Chip | None) -> int:
    _check_transfer_counts(banked, transfers)
    if chip in TRANSFER_CHIPS:
        return banked
    used = min(transfers, banked)
    return min(MAX_FREE_TRANSFERS, banked - used + 1)


def hit_cost(banked: int, transfers: int, chip: Chip | None) -> int:
    _check_transfer_counts(banked, transfers)
    if chip in TRANSFER_CHIPS:
        return 0
    return HIT_COST * max(0, transfers - banked)


FIRST_GAMEWEEK = 1
HALF_ONE_LAST_GAMEWEEK = 19
LAST_GAMEWEEK = 38


def _in_season(gameweek: int) -> bool:
    return FIRST_GAMEWEEK <= gameweek <= LAST_GAMEWEEK


def chip_half(gameweek: int) -> Literal[1, 2]:
    if not _in_season(gameweek):
        raise ValueError(
            f"gameweek must be between {FIRST_GAMEWEEK} and {LAST_GAMEWEEK}"
        )
    return 1 if gameweek <= HALF_ONE_LAST_GAMEWEEK else 2


def chip_expiry(gameweek: int) -> int:
    return HALF_ONE_LAST_GAMEWEEK if chip_half(gameweek) == 1 else LAST_GAMEWEEK


@dataclass(frozen=True, slots=True)
class ChipPlay:
    chip: Chip
    gameweek: int


def remaining_chips(gameweek: int, played: Iterable[ChipPlay]) -> frozenset[Chip]:
    half = chip_half(gameweek)
    return frozenset(Chip) - {
        play.chip for play in played if chip_half(play.gameweek) == half
    }


def validate_chip_play(
    chip: Chip, gameweek: int, played: Sequence[ChipPlay]
) -> tuple[Violation, ...]:
    if not _in_season(gameweek):
        return (
            Violation(
                ViolationCode.INVALID_GAMEWEEK,
                f"gameweek must be between {FIRST_GAMEWEEK} and {LAST_GAMEWEEK}",
            ),
        )
    violations: list[Violation] = []
    if chip not in remaining_chips(gameweek, played):
        violations.append(
            Violation(
                ViolationCode.CHIP_UNAVAILABLE,
                f"{Chip(chip).value} already played in this half",
            )
        )
    if any(play.gameweek == gameweek for play in played):
        violations.append(
            Violation(
                ViolationCode.ONE_CHIP_PER_GAMEWEEK,
                f"a chip is already played in gameweek {gameweek}",
            )
        )
    if chip == Chip.FREE_HIT and gameweek == FIRST_GAMEWEEK:
        violations.append(
            Violation(
                ViolationCode.FREE_HIT_GAMEWEEK_ONE,
                "free hit cannot be played in gameweek 1",
            )
        )
    if chip == Chip.FREE_HIT and any(
        play.chip == Chip.FREE_HIT and abs(play.gameweek - gameweek) == 1
        for play in played
    ):
        violations.append(
            Violation(
                ViolationCode.CONSECUTIVE_FREE_HIT,
                "free hit cannot be played in consecutive gameweeks",
            )
        )
    return tuple(violations)


def validate_chip_plan(plays: Sequence[ChipPlay]) -> tuple[Violation, ...]:
    """Judge a whole chip sequence against the season's chip rules.

    `plays` is every play being judged: history plus any proposed or already
    active plays, each appearing once; do not pre-filter. Each play is judged
    against every other entry by its position in the sequence, never by
    equality, so a play is never compared with itself and a genuine duplicate
    entry is still caught.

    A play outside the season is an `INVALID_GAMEWEEK` and takes no part in the
    other rules. Each half allows each chip once: the first use, by gameweek and
    then by position in `plays`, stands and every later use in that half is a
    `CHIP_UNAVAILABLE`. A gameweek with more than one play is one
    `ONE_CHIP_PER_GAMEWEEK`. A Free Hit in gameweek 1 is a
    `FREE_HIT_GAMEWEEK_ONE`, and Free Hits in consecutive gameweeks are one
    `CONSECUTIVE_FREE_HIT` per adjacent pair, reported at the later gameweek.

    Violations come ordered by gameweek, then by `ViolationCode` declaration order.
    """
    found: list[tuple[int, Violation]] = []

    def report(gameweek: int, code: ViolationCode, detail: str) -> None:
        found.append((gameweek, Violation(code, detail)))

    for play in plays:
        if not _in_season(play.gameweek):
            report(
                play.gameweek,
                ViolationCode.INVALID_GAMEWEEK,
                f"gameweek {play.gameweek} is not between {FIRST_GAMEWEEK} and {LAST_GAMEWEEK}",
            )
    in_season = [play for play in plays if _in_season(play.gameweek)]

    used: set[tuple[Chip, int]] = set()
    # A stable sort: the earlier gameweek, then the earlier entry, is the first use.
    for play in sorted(in_season, key=lambda entry: entry.gameweek):
        chip_in_half = (play.chip, chip_half(play.gameweek))
        if chip_in_half in used:
            report(
                play.gameweek,
                ViolationCode.CHIP_UNAVAILABLE,
                f"{play.chip} in gameweek {play.gameweek} was already played in this half",
            )
        used.add(chip_in_half)

    for gameweek, count in Counter(play.gameweek for play in in_season).items():
        if count > 1:
            report(
                gameweek,
                ViolationCode.ONE_CHIP_PER_GAMEWEEK,
                f"gameweek {gameweek} has {count} chips",
            )

    for play in in_season:
        if play.chip == Chip.FREE_HIT and play.gameweek == FIRST_GAMEWEEK:
            report(
                play.gameweek,
                ViolationCode.FREE_HIT_GAMEWEEK_ONE,
                "free hit cannot be played in gameweek 1",
            )

    free_hit_gameweeks = {
        play.gameweek for play in in_season if play.chip == Chip.FREE_HIT
    }
    for gameweek in free_hit_gameweeks:
        if gameweek + 1 in free_hit_gameweeks:
            report(
                gameweek + 1,
                ViolationCode.CONSECUTIVE_FREE_HIT,
                f"free hits in consecutive gameweeks {gameweek} and {gameweek + 1}",
            )

    code_order = {code: index for index, code in enumerate(ViolationCode)}
    found.sort(key=lambda item: (item[0], code_order[item[1].code]))
    return tuple(violation for _, violation in found)


TEAM_CHIPS = frozenset({Chip.BENCH_BOOST, Chip.TRIPLE_CAPTAIN})
CONFIRMATION_PHRASES: Mapping[Chip, str] = MappingProxyType(
    {Chip.WILDCARD: "CONFIRM WILDCARD", Chip.FREE_HIT: "CONFIRM FREE HIT"}
)


def is_reversible(chip: Chip) -> bool:
    return chip in TEAM_CHIPS


def confirmation_phrase(chip: Chip) -> str | None:
    return CONFIRMATION_PHRASES.get(chip)


DEFENSIVE_CONTRIBUTION_POINTS = 2
DEFENDER_CBIT_THRESHOLD = 10
CBIRT_THRESHOLD = 12


def defensive_contribution_points(
    position: Position, cbit: int, recoveries: int
) -> int:
    if cbit < 0 or recoveries < 0:
        raise ValueError("counts must not be negative")
    if position == Position.GK:
        return 0
    if position == Position.DEF:
        earned = cbit >= DEFENDER_CBIT_THRESHOLD
    else:
        earned = cbit + recoveries >= CBIRT_THRESHOLD
    return DEFENSIVE_CONTRIBUTION_POINTS if earned else 0


@dataclass(frozen=True, slots=True)
class BpsWeights:
    cbi_actions_per_point: int = 3
    times_tackled: int = 0
    save: int = 2
    save_inside_box: int = 1
    big_chance_save: int = 1
    penalty_save: int = 7


BPS_WEIGHTS = BpsWeights()


@dataclass(frozen=True, slots=True)
class BpsEvents:
    """Counted events of one player in one match.

    `saves` excludes penalty saves. `saves_inside_box` and `big_chance_saves`
    are subsets of `saves`, not extra saves. Every penalty save is also a
    big-chance save, so `penalty_saves` earns the big-chance bonus as well.
    """

    cbi: int = 0
    times_tackled: int = 0
    saves: int = 0
    saves_inside_box: int = 0
    big_chance_saves: int = 0
    penalty_saves: int = 0


def rebalanced_bps(events: BpsEvents, weights: BpsWeights = BPS_WEIGHTS) -> int:
    return (
        events.cbi // weights.cbi_actions_per_point
        + events.times_tackled * weights.times_tackled
        + events.saves * weights.save
        + events.saves_inside_box * weights.save_inside_box
        + events.big_chance_saves * weights.big_chance_save
        + events.penalty_saves * (weights.penalty_save + weights.big_chance_save)
    )


@dataclass(frozen=True, slots=True)
class MatchBps:
    player_id: int
    minutes: int
    bps: int


BONUS_BY_RANK: Mapping[int, int] = MappingProxyType({1: 3, 2: 2, 3: 1})


def match_bonus(players: Iterable[MatchBps]) -> dict[int, int]:
    scores = [player for player in players if player.minutes > 0]
    bonus: dict[int, int] = {}
    for player in scores:
        rank = 1 + sum(1 for other in scores if other.bps > player.bps)
        if rank in BONUS_BY_RANK:
            bonus[player.player_id] = BONUS_BY_RANK[rank]
    return bonus


class GameweekStatus(StrEnum):
    PROVISIONAL = "PROVISIONAL"
    FINALIZED = "FINALIZED"


def gameweek_status(data_checked: bool) -> GameweekStatus:
    return GameweekStatus.FINALIZED if data_checked else GameweekStatus.PROVISIONAL


YELLOW_CARD_RISK_COUNTS = frozenset({4, 9, 14})


def yellow_card_risk(yellow_cards: int) -> bool:
    return yellow_cards in YELLOW_CARD_RISK_COUNTS


PROVISIONAL_BONUS_MINUTE = 20


def provisional_bonus_available(match_minute: int) -> bool:
    return match_minute >= PROVISIONAL_BONUS_MINUTE


FINALIZATION_ZONE = ZoneInfo("Europe/London")
FINALIZATION_TIME = time(9, 0)


def finalization_time(final_match_end: datetime) -> datetime:
    if final_match_end.utcoffset() is None:
        raise ValueError("final_match_end must be timezone-aware")
    local_end = final_match_end.astimezone(FINALIZATION_ZONE)
    day = local_end.date()
    while True:
        candidate = datetime.combine(day, FINALIZATION_TIME, tzinfo=FINALIZATION_ZONE)
        if candidate.astimezone(UTC) > final_match_end:
            return candidate.astimezone(UTC)
        day += timedelta(days=1)


@dataclass(frozen=True, slots=True)
class Transfer:
    element_in: int
    element_out: int
    purchase_price: int
    selling_price: int


@dataclass(frozen=True, slots=True)
class TransfersPayload:
    entry: int
    event: int
    transfers: tuple[Transfer, ...]
    chip: Chip | None = None


def validate_transfers_payload(
    payload: TransfersPayload, next_gameweek: int
) -> tuple[Violation, ...]:
    violations: list[Violation] = []
    if payload.event != next_gameweek:
        violations.append(
            Violation(
                ViolationCode.WRONG_GAMEWEEK,
                f"event {payload.event} is not the next gameweek {next_gameweek}",
            )
        )
    if payload.chip is not None and payload.chip not in TRANSFER_CHIPS:
        violations.append(
            Violation(
                ViolationCode.CHIP_NOT_ALLOWED,
                f"chip {payload.chip} cannot be played with transfers",
            )
        )
    if not payload.transfers:
        violations.append(
            Violation(ViolationCode.NO_TRANSFERS, "the batch has no transfers")
        )
    moves = Counter(
        element
        for transfer in payload.transfers
        for element in (transfer.element_in, transfer.element_out)
    )
    violations.extend(
        Violation(
            ViolationCode.DUPLICATE_PLAYER, f"player {element} moves {count} times"
        )
        for element, count in sorted(moves.items())
        if count > 1
    )
    violations.extend(
        Violation(
            ViolationCode.INVALID_PRICE,
            f"transfer {transfer.element_out} to {transfer.element_in} has a price that is not positive",
        )
        for transfer in payload.transfers
        if transfer.purchase_price <= 0 or transfer.selling_price <= 0
    )
    return tuple(violations)


STARTING_SLOTS = range(1, 12)
GOALKEEPER_SLOTS = frozenset({1, 12})
BENCH_OUTFIELD_SLOTS = range(13, 16)


@dataclass(frozen=True, slots=True)
class Pick:
    element: int
    position: int
    is_captain: bool = False
    is_vice_captain: bool = False


@dataclass(frozen=True, slots=True)
class MyTeamPayload:
    picks: tuple[Pick, ...]
    chip: Chip | None = None


def validate_my_team_payload(
    payload: MyTeamPayload, positions: Mapping[int, Position]
) -> tuple[Violation, ...]:
    violations: list[Violation] = []
    slots = sorted(pick.position for pick in payload.picks)
    elements = {pick.element for pick in payload.picks}
    if slots != list(range(1, SQUAD_SIZE + 1)) or len(elements) != SQUAD_SIZE:
        violations.append(
            Violation(
                ViolationCode.PICK_SLOTS,
                f"picks must fill slots 1 to {SQUAD_SIZE} once with {SQUAD_SIZE} different players",
            )
        )
    violations.extend(
        Violation(ViolationCode.UNKNOWN_PLAYER, f"player {element} is not known")
        for element in sorted(elements - positions.keys())
    )
    captains = [pick for pick in payload.picks if pick.is_captain]
    vices = [pick for pick in payload.picks if pick.is_vice_captain]
    if len(captains) != 1:
        violations.append(
            Violation(
                ViolationCode.CAPTAINCY,
                f"expected 1 captain, got {len(captains)}",
            )
        )
    if len(vices) != 1:
        violations.append(
            Violation(
                ViolationCode.CAPTAINCY,
                f"expected 1 vice-captain, got {len(vices)}",
            )
        )
    if any(pick.is_captain and pick.is_vice_captain for pick in payload.picks):
        violations.append(
            Violation(
                ViolationCode.CAPTAINCY, "the captain cannot also be vice-captain"
            )
        )
    violations.extend(
        Violation(
            ViolationCode.CAPTAIN_ON_BENCH,
            f"player {pick.element} in slot {pick.position} is on the bench",
        )
        for pick in payload.picks
        if (pick.is_captain or pick.is_vice_captain) and pick.position > STARTERS
    )
    violations.extend(
        Violation(
            ViolationCode.SLOT_POSITION,
            f"player {pick.element} in slot {pick.position} is a {Position(positions[pick.element]).name}",
        )
        for pick in payload.picks
        if pick.element in positions
        and (positions[pick.element] == Position.GK)
        != (pick.position in GOALKEEPER_SLOTS)
    )
    starters = [pick for pick in payload.picks if pick.position in STARTING_SLOTS]
    if len(starters) == STARTERS and all(
        pick.element in positions for pick in starters
    ):
        violations.extend(
            validate_starting_xi([positions[pick.element] for pick in starters])
        )
    if payload.chip is not None and payload.chip not in TEAM_CHIPS:
        violations.append(
            Violation(
                ViolationCode.CHIP_NOT_ALLOWED,
                f"chip {payload.chip} cannot be played with a team change",
            )
        )
    return tuple(violations)
