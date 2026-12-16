from dataclasses import replace

import pytest

from app.domain.rules.season_2026_27 import (
    Chip,
    Position,
    SquadPlayer,
    ViolationCode,
    validate_squad,
    within_budget,
)


def make_squad(gk=2, defenders=5, midfielders=5, forwards=3, clubs=8):
    positions = (
        [Position.GK] * gk
        + [Position.DEF] * defenders
        + [Position.MID] * midfielders
        + [Position.FWD] * forwards
    )
    return [
        SquadPlayer(player_id=index + 1, position=position, club_id=index % clubs + 1)
        for index, position in enumerate(positions)
    ]


def with_club(squad, club_id, indexes):
    return [
        replace(player, club_id=club_id) if index in indexes else player
        for index, player in enumerate(squad)
    ]


def test_a_legal_squad_has_no_violations():
    assert validate_squad(make_squad()) == ()


def codes(violations):
    return {violation.code for violation in violations}


def test_a_squad_must_have_fifteen_players():
    squad = make_squad(midfielders=4)

    assert codes(validate_squad(squad)) == {ViolationCode.SQUAD_SIZE}


def test_a_player_may_appear_once():
    squad = make_squad()
    squad[1] = SquadPlayer(
        player_id=squad[0].player_id,
        position=squad[1].position,
        club_id=squad[1].club_id,
    )

    assert codes(validate_squad(squad)) == {ViolationCode.DUPLICATE_PLAYER}


def test_a_squad_needs_two_five_five_three():
    squad = make_squad(gk=3, defenders=4)

    violations = validate_squad(squad)

    assert codes(violations) == {ViolationCode.POSITION_QUOTA}
    assert {violation.detail.split()[0] for violation in violations} == {"GK", "DEF"}


@pytest.mark.parametrize(
    ("from_club_seven", "expected"), [(1, set()), (2, {ViolationCode.CLUB_LIMIT})]
)
def test_a_club_may_supply_at_most_three(from_club_seven, expected):
    squad = with_club(make_squad(), 7, range(from_club_seven))

    assert codes(validate_squad(squad)) == expected


def test_the_initial_budget_is_one_hundred_million():
    assert within_budget(1000) is True
    assert within_budget(1001) is False


def test_squad_violations_follow_the_code_order():
    squad = with_club(make_squad(gk=3, defenders=4), 7, range(2))

    assert tuple(violation.code for violation in validate_squad(squad)) == (
        ViolationCode.POSITION_QUOTA,
        ViolationCode.POSITION_QUOTA,
        ViolationCode.CLUB_LIMIT,
    )


def test_duplicates_are_reported_by_player_id():
    squad = make_squad()
    squad[7] = replace(squad[7], player_id=9)
    squad[10] = replace(squad[10], player_id=16)
    squad[14] = replace(squad[14], player_id=16)

    assert [violation.detail for violation in validate_squad(squad)] == [
        "player 9 appears more than once",
        "player 16 appears more than once",
    ]


def test_club_limits_are_reported_by_club_id():
    squad = with_club(with_club(make_squad(), 8, range(4)), 7, range(4, 8))

    assert [violation.detail for violation in validate_squad(squad)] == [
        "club 7 supplies 5, at most 3",
        "club 8 supplies 4, at most 3",
    ]


def test_a_custom_budget_replaces_the_initial_one():
    assert within_budget(1050, budget=1050) is True
    assert within_budget(1051, budget=1050) is False


def test_positions_carry_the_fpl_element_types():
    assert [int(position) for position in Position] == [1, 2, 3, 4]


def test_chips_carry_the_fpl_api_names():
    assert [chip.value for chip in Chip] == ["wildcard", "freehit", "bboost", "3xc"]
