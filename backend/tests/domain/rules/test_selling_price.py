import pytest

from app.domain.rules.season_2026_27 import selling_price


@pytest.mark.parametrize(
    ("purchase_price", "now_cost", "expected"),
    [(50, 53, 51), (50, 52, 51), (50, 51, 50), (100, 125, 112)],
)
def test_a_rise_keeps_half_the_profit_rounded_down(purchase_price, now_cost, expected):
    assert selling_price(purchase_price, now_cost) == expected
