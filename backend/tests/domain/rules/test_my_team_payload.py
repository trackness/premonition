from dataclasses import replace

import pytest

from app.domain.rules.season_2026_27 import (
    Chip,
    MyTeamPayload,
    Pick,
    Position,
    ViolationCode,
    validate_my_team_payload,
)

POSITIONS = {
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


TWO_FIVE_THREE = {
    1: Position.GK,
    2: Position.DEF,
    3: Position.DEF,
    4: Position.MID,
    5: Position.MID,
    6: Position.MID,
    7: Position.MID,
    8: Position.MID,
    9: Position.FWD,
    10: Position.FWD,
    11: Position.FWD,
    12: Position.GK,
    13: Position.DEF,
    14: Position.DEF,
    15: Position.DEF,
}


def codes(violations):
    return {violation.code for violation in violations}


CAPTAIN_SLOT = 7
VICE_SLOT = 9


def picks() -> list[Pick]:
    return [
        Pick(
            element=slot,
            position=slot,
            is_captain=slot == CAPTAIN_SLOT,
            is_vice_captain=slot == VICE_SLOT,
        )
        for slot in range(1, 16)
    ]


def payload(team: list[Pick] | None = None, chip: Chip | None = None):
    return MyTeamPayload(
        picks=tuple(picks() if team is None else team),
        chip=chip,
    )


@pytest.mark.parametrize("chip", [None, Chip.TRIPLE_CAPTAIN])
def test_a_valid_team_has_no_violations(chip):
    assert validate_my_team_payload(payload(chip=chip), POSITIONS) == ()


def with_pick(team: list[Pick], slot: int, **changes) -> list[Pick]:
    return [
        replace(pick, **changes) if pick.position == slot else pick for pick in team
    ]


def repeated_slot() -> list[Pick]:
    return with_pick(picks(), 3, position=2)


def fourteen_picks() -> list[Pick]:
    return picks()[:14]


def repeated_element() -> list[Pick]:
    return with_pick(picks(), 3, element=2)


@pytest.mark.parametrize("team", [repeated_slot, fourteen_picks, repeated_element])
def test_picks_fill_slots_one_to_fifteen_once(team):
    violations = validate_my_team_payload(payload(team()), POSITIONS)

    assert codes(violations) == {ViolationCode.PICK_SLOTS}


def test_every_pick_is_a_known_player():
    known = {
        element: position for element, position in POSITIONS.items() if element != 15
    }

    violations = validate_my_team_payload(payload(), known)

    assert codes(violations) == {ViolationCode.UNKNOWN_PLAYER}


def no_captain() -> list[Pick]:
    return with_pick(picks(), CAPTAIN_SLOT, is_captain=False)


def two_captains() -> list[Pick]:
    return with_pick(picks(), 8, is_captain=True)


def captain_is_vice() -> list[Pick]:
    team = with_pick(picks(), VICE_SLOT, is_vice_captain=False)
    return with_pick(team, CAPTAIN_SLOT, is_vice_captain=True)


def no_vice() -> list[Pick]:
    return with_pick(picks(), VICE_SLOT, is_vice_captain=False)


def two_vices() -> list[Pick]:
    return with_pick(picks(), 8, is_vice_captain=True)


@pytest.mark.parametrize(
    "team", [no_captain, two_captains, captain_is_vice, no_vice, two_vices]
)
def test_one_captain_and_one_distinct_vice(team):
    violations = validate_my_team_payload(payload(team()), POSITIONS)

    assert codes(violations) == {ViolationCode.CAPTAINCY}


def captain_on_bench() -> list[Pick]:
    team = with_pick(picks(), CAPTAIN_SLOT, is_captain=False)
    return with_pick(team, 13, is_captain=True)


def vice_on_bench() -> list[Pick]:
    team = with_pick(picks(), VICE_SLOT, is_vice_captain=False)
    return with_pick(team, 13, is_vice_captain=True)


@pytest.mark.parametrize("team", [captain_on_bench, vice_on_bench])
def test_captain_and_vice_start(team):
    violations = validate_my_team_payload(payload(team()), POSITIONS)

    assert codes(violations) == {ViolationCode.CAPTAIN_ON_BENCH}


def test_a_captain_may_start_in_slot_eleven():
    team = with_pick(picks(), CAPTAIN_SLOT, is_captain=False)
    team = with_pick(team, 11, is_captain=True)

    assert validate_my_team_payload(payload(team), POSITIONS) == ()


@pytest.mark.parametrize(
    ("swapped", "details"),
    [
        (
            {12: 13, 13: 12},
            ["player 12 in slot 13 is a GK", "player 13 in slot 12 is a DEF"],
        ),
        (
            {1: 5, 5: 1},
            ["player 1 in slot 5 is a GK", "player 5 in slot 1 is a DEF"],
        ),
    ],
)
def test_goalkeepers_sit_in_slots_one_and_twelve(swapped, details):
    team = [
        replace(pick, position=swapped.get(pick.position, pick.position))
        for pick in picks()
    ]

    violations = validate_my_team_payload(payload(team), POSITIONS)

    assert [violation.detail for violation in violations] == details


def test_the_starting_eleven_is_a_legal_formation():
    violations = validate_my_team_payload(payload(), TWO_FIVE_THREE)

    assert codes(violations) == {ViolationCode.FORMATION}


def test_only_bench_boost_or_triple_captain_ride_on_my_team():
    violations = validate_my_team_payload(payload(chip=Chip.WILDCARD), POSITIONS)

    assert codes(violations) == {ViolationCode.CHIP_NOT_ALLOWED}


def test_formation_is_judged_only_on_a_complete_known_eleven():
    unknown_starter = {
        element: position for element, position in POSITIONS.items() if element != 5
    }
    missing_starter = [pick for pick in picks() if pick.position != 3]

    assert codes(validate_my_team_payload(payload(), unknown_starter)) == {
        ViolationCode.UNKNOWN_PLAYER
    }
    assert codes(validate_my_team_payload(payload(missing_starter), POSITIONS)) == {
        ViolationCode.PICK_SLOTS
    }


def test_team_violations_follow_the_code_order():
    violations = validate_my_team_payload(
        payload(no_vice(), chip=Chip.WILDCARD), TWO_FIVE_THREE
    )

    assert tuple(violation.code for violation in violations) == (
        ViolationCode.FORMATION,
        ViolationCode.CHIP_NOT_ALLOWED,
        ViolationCode.CAPTAINCY,
    )


def test_unknown_players_are_reported_by_id():
    team = with_pick(picks(), 15, element=16)
    known = {
        element: position for element, position in POSITIONS.items() if element != 9
    }

    violations = validate_my_team_payload(payload(team), known)

    assert [violation.detail for violation in violations] == [
        "player 9 is not known",
        "player 16 is not known",
    ]
