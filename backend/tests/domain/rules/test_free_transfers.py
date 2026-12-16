import pytest

from app.domain.rules.season_2026_27 import next_free_transfers


@pytest.mark.parametrize(("banked", "expected"), [(1, 2), (0, 1)])
def test_an_unused_free_transfer_banks_one_more(banked, expected):
    assert next_free_transfers(banked, 0, None) == expected
