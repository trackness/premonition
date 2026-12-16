import pytest

from app.domain.rules.season_2026_27 import (
    Position,
    ViolationCode,
    validate_starting_xi,
)


def lineup(defenders, midfielders, forwards, goalkeepers=1):
    return (
        [Position.GK] * goalkeepers
        + [Position.DEF] * defenders
        + [Position.MID] * midfielders
        + [Position.FWD] * forwards
    )


@pytest.mark.parametrize(
    ("defenders", "midfielders", "forwards"),
    [
        (3, 4, 3),
        (3, 5, 2),
        (4, 3, 3),
        (4, 4, 2),
        (4, 5, 1),
        (5, 2, 3),
        (5, 3, 2),
        (5, 4, 1),
    ],
)
def test_every_legal_formation_passes(defenders, midfielders, forwards):
    assert validate_starting_xi(lineup(defenders, midfielders, forwards)) == ()


def codes(violations):
    return {violation.code for violation in violations}


def test_a_lineup_has_eleven_starters():
    assert codes(validate_starting_xi(lineup(4, 4, 1))) == {ViolationCode.STARTER_COUNT}


@pytest.mark.parametrize(
    "positions",
    [lineup(4, 3, 2, goalkeepers=2), lineup(4, 4, 3, goalkeepers=0)],
)
def test_a_lineup_has_exactly_one_goalkeeper(positions):
    assert codes(validate_starting_xi(positions)) == {ViolationCode.GOALKEEPER_COUNT}


@pytest.mark.parametrize(
    ("defenders", "midfielders", "forwards"),
    [(2, 5, 3), (5, 1, 4), (4, 6, 0)],
)
def test_outfield_minimums_hold(defenders, midfielders, forwards):
    violations = validate_starting_xi(lineup(defenders, midfielders, forwards))
    assert codes(violations) == {ViolationCode.FORMATION}


def test_lineup_violations_follow_the_code_order():
    positions = lineup(2, 5, 3, goalkeepers=2)

    assert tuple(violation.code for violation in validate_starting_xi(positions)) == (
        ViolationCode.STARTER_COUNT,
        ViolationCode.GOALKEEPER_COUNT,
        ViolationCode.FORMATION,
    )
