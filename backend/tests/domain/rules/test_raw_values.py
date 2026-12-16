from dataclasses import replace

from app.domain.rules.season_2026_27 import (
    ChipPlay,
    MyTeamPayload,
    Pick,
    Position,
    ViolationCode,
    defensive_contribution_points,
    validate_chip_play,
    validate_my_team_payload,
    validate_starting_xi,
)

ENUM_POSITIONS = {
    1: Position.GK,
    2: Position.DEF,
    3: Position.DEF,
    4: Position.DEF,
    5: Position.DEF,
    6: Position.MID,
    7: Position.MID,
    8: Position.MID,
    9: Position.MID,
    10: Position.FWD,
    11: Position.FWD,
    12: Position.GK,
    13: Position.DEF,
    14: Position.MID,
    15: Position.FWD,
}
RAW_POSITIONS = {element: int(position) for element, position in ENUM_POSITIONS.items()}


def test_rules_accept_raw_int_positions_and_str_chips():
    picks = [
        Pick(
            element=slot, position=slot, is_captain=slot == 7, is_vice_captain=slot == 9
        )
        for slot in range(1, 16)
    ]
    swapped = {12: 13, 13: 12}
    misplaced = MyTeamPayload(
        picks=tuple(
            replace(pick, position=swapped.get(pick.position, pick.position))
            for pick in picks
        ),
        chip=None,
    )
    expected = validate_my_team_payload(misplaced, ENUM_POSITIONS)
    assert ViolationCode.SLOT_POSITION in {v.code for v in expected}

    assert defensive_contribution_points(1, 30, 30) == 0  # ty: ignore[invalid-argument-type]
    assert validate_starting_xi([1, 2, 2, 2, 2, 3, 3, 3, 3, 4, 4]) == ()  # ty: ignore[invalid-argument-type]
    assert validate_my_team_payload(misplaced, RAW_POSITIONS) == expected  # ty: ignore[invalid-argument-type]
    assert {
        v.code
        for v in validate_chip_play("freehit", 20, [ChipPlay("freehit", 19)])  # ty: ignore[invalid-argument-type]
    } == {ViolationCode.CONSECUTIVE_FREE_HIT}
