import pytest

from app.domain.rules.season_2026_27 import (
    Chip,
    ChipPlay,
    ViolationCode,
    chip_expiry,
    chip_half,
    confirmation_phrase,
    is_reversible,
    remaining_chips,
    validate_chip_play,
)


def codes(violations):
    return {violation.code for violation in violations}


def test_gameweeks_split_into_two_halves():
    assert chip_half(1) == chip_half(19) == 1
    assert chip_half(20) == chip_half(38) == 2
    assert chip_expiry(7) == 19
    assert chip_expiry(20) == 38
    for gameweek in (0, 39):
        with pytest.raises(ValueError, match="gameweek"):
            chip_half(gameweek)


def test_each_half_has_all_four_chips():
    assert remaining_chips(1, []) == remaining_chips(20, []) == frozenset(Chip)


def test_a_chip_played_in_a_half_is_gone_for_that_half_only():
    played = [ChipPlay(Chip.WILDCARD, 5)]
    assert Chip.WILDCARD not in remaining_chips(10, played)
    assert Chip.WILDCARD in remaining_chips(20, played)
    assert codes(validate_chip_play(Chip.WILDCARD, 10, played)) == {
        ViolationCode.CHIP_UNAVAILABLE
    }


def test_set_one_does_not_carry_into_set_two():
    played = [
        ChipPlay(chip, 20)
        for chip in (
            Chip.WILDCARD,
            Chip.FREE_HIT,
            Chip.BENCH_BOOST,
            Chip.TRIPLE_CAPTAIN,
        )
    ]
    assert remaining_chips(21, played) == frozenset()


def test_one_chip_per_gameweek():
    violations = validate_chip_play(
        Chip.BENCH_BOOST, 12, [ChipPlay(Chip.TRIPLE_CAPTAIN, 12)]
    )
    assert codes(violations) == {ViolationCode.ONE_CHIP_PER_GAMEWEEK}


def test_no_free_hit_in_gameweek_one():
    assert codes(validate_chip_play(Chip.FREE_HIT, 1, [])) == {
        ViolationCode.FREE_HIT_GAMEWEEK_ONE
    }


@pytest.mark.parametrize(
    ("gameweek", "played", "expected"),
    [
        (20, [ChipPlay(Chip.FREE_HIT, 19)], {ViolationCode.CONSECUTIVE_FREE_HIT}),
        (19, [ChipPlay(Chip.FREE_HIT, 20)], {ViolationCode.CONSECUTIVE_FREE_HIT}),
        (21, [ChipPlay(Chip.FREE_HIT, 19)], set()),
    ],
)
def test_no_free_hit_in_consecutive_gameweeks_even_across_halves(
    gameweek, played, expected
):
    assert codes(validate_chip_play(Chip.FREE_HIT, gameweek, played)) == expected


def test_gameweek_must_be_in_the_season():
    assert codes(validate_chip_play(Chip.WILDCARD, 39, [])) == {
        ViolationCode.INVALID_GAMEWEEK
    }


@pytest.mark.parametrize(
    ("chip", "reversible", "phrase"),
    [
        (Chip.WILDCARD, False, "CONFIRM WILDCARD"),
        (Chip.FREE_HIT, False, "CONFIRM FREE HIT"),
        (Chip.BENCH_BOOST, True, None),
        (Chip.TRIPLE_CAPTAIN, True, None),
    ],
)
def test_only_bench_boost_and_triple_captain_can_be_cancelled(chip, reversible, phrase):
    assert is_reversible(chip) is reversible
    assert confirmation_phrase(chip) == phrase
