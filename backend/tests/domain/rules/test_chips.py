import pytest

from app.domain.rules.season_2026_27 import (
    Chip,
    ChipPlay,
    chip_expiry,
    chip_half,
    confirmation_phrase,
    is_reversible,
    remaining_chips,
    validate_chip_plan,
)


def test_gameweeks_split_into_two_halves():
    assert chip_half(1) == chip_half(19) == 1
    assert chip_half(20) == chip_half(38) == 2
    assert chip_expiry(7) == 19
    assert chip_expiry(20) == 38
    for gameweek in (0, 39):
        with pytest.raises(ValueError, match="gameweek must be between 1 and 38"):
            chip_half(gameweek)


def test_each_half_has_all_four_chips():
    assert remaining_chips(1, []) == remaining_chips(20, []) == frozenset(Chip)


def test_a_chip_played_in_a_half_is_gone_for_that_half_only():
    played = [ChipPlay(Chip.WILDCARD, 5)]
    assert Chip.WILDCARD not in remaining_chips(10, played)
    assert Chip.WILDCARD in remaining_chips(20, played)
    assert remaining_chips(21, [ChipPlay(chip, 20) for chip in Chip]) == frozenset()


@pytest.mark.parametrize("chip", [Chip.WILDCARD, Chip.BENCH_BOOST, Chip.TRIPLE_CAPTAIN])
def test_only_a_free_hit_is_barred_from_gameweek_one(chip):
    assert validate_chip_plan([ChipPlay(chip, 1)]) == ()


def test_other_chips_may_be_played_next_to_a_free_hit():
    plan = [ChipPlay(Chip.WILDCARD, 5), ChipPlay(Chip.FREE_HIT, 6)]
    assert validate_chip_plan(plan) == ()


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
