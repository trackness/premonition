import pytest

from app.domain.rules.season_2026_27 import (
    Chip,
    chip_expiry,
    chip_half,
    remaining_chips,
)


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
