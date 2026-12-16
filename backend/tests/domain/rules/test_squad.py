import pytest

from app.domain.rules.season_2026_27 import (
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
    squad = make_squad()
    squad = [
        SquadPlayer(
            player_id=player.player_id,
            position=player.position,
            club_id=7 if index < from_club_seven else player.club_id,
        )
        for index, player in enumerate(squad)
    ]

    assert codes(validate_squad(squad)) == expected


def test_the_initial_budget_is_one_hundred_million():
    assert within_budget(1000) is True
    assert within_budget(1001) is False


def test_squad_violations_follow_the_code_order():
    squad = [
        SquadPlayer(
            player_id=player.player_id,
            position=player.position,
            club_id=7 if index < 2 else player.club_id,
        )
        for index, player in enumerate(make_squad(gk=3, defenders=4))
    ]

    assert tuple(violation.code for violation in validate_squad(squad)) == (
        ViolationCode.POSITION_QUOTA,
        ViolationCode.POSITION_QUOTA,
        ViolationCode.CLUB_LIMIT,
    )
