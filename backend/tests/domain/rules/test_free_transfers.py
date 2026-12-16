import pytest

from app.domain.rules.season_2026_27 import Chip, next_free_transfers


@pytest.mark.parametrize(("banked", "expected"), [(1, 2), (0, 1)])
def test_an_unused_free_transfer_banks_one_more(banked, expected):
    assert next_free_transfers(banked, 0, None) == expected


@pytest.mark.parametrize(("banked", "transfers", "expected"), [(3, 2, 2), (2, 5, 1)])
def test_spent_free_transfers_leave_the_rest_plus_one(banked, transfers, expected):
    assert next_free_transfers(banked, transfers, None) == expected


@pytest.mark.parametrize("banked", [5, 4])
def test_banking_caps_at_five(banked):
    assert next_free_transfers(banked, 0, None) == 5


@pytest.mark.parametrize(
    ("banked", "transfers", "chip"),
    [(4, 9, Chip.WILDCARD), (5, 3, Chip.FREE_HIT), (0, 15, Chip.WILDCARD)],
)
def test_wildcard_and_free_hit_preserve_the_bank(banked, transfers, chip):
    assert next_free_transfers(banked, transfers, chip) == banked
