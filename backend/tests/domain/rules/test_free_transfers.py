import pytest

from app.domain.rules.season_2026_27 import Chip, hit_cost, next_free_transfers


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


@pytest.mark.parametrize(
    ("banked", "transfers", "chip", "expected"),
    [
        (1, 3, None, 8),
        (2, 2, None, 0),
        (0, 12, Chip.WILDCARD, 0),
        (1, 4, Chip.BENCH_BOOST, 12),
    ],
)
def test_each_transfer_beyond_the_bank_costs_four(banked, transfers, chip, expected):
    assert hit_cost(banked, transfers, chip) == expected


@pytest.mark.parametrize(("banked", "transfers"), [(3, 1), (5, 0)])
def test_transfers_within_the_bank_cost_nothing(banked, transfers):
    assert hit_cost(banked, transfers, None) == 0


@pytest.mark.parametrize(
    ("banked", "transfers", "message"),
    [
        (-1, 0, "banked must be between 0 and 5"),
        (6, 0, "banked must be between 0 and 5"),
        (0, -1, "transfers must not be negative"),
    ],
)
@pytest.mark.parametrize("function", [next_free_transfers, hit_cost])
@pytest.mark.parametrize("chip", [None, Chip.WILDCARD, Chip.FREE_HIT])
def test_out_of_range_inputs_are_rejected(function, chip, banked, transfers, message):
    with pytest.raises(ValueError, match=message):
        function(banked, transfers, chip)
