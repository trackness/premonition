import pytest

from app.domain.rules.season_2026_27 import selling_price


@pytest.mark.parametrize(
    ("purchase_price", "now_cost", "expected"),
    [(50, 53, 51), (50, 52, 51), (50, 51, 50), (100, 125, 112)],
)
def test_a_rise_keeps_half_the_profit_rounded_down(purchase_price, now_cost, expected):
    assert selling_price(purchase_price, now_cost) == expected


@pytest.mark.parametrize(("purchase_price", "now_cost"), [(50, 48), (50, 50)])
def test_a_fall_or_no_change_sells_at_the_current_price(purchase_price, now_cost):
    assert selling_price(purchase_price, now_cost) == now_cost


@pytest.mark.parametrize(("purchase_price", "now_cost"), [(0, 50), (50, -1)])
def test_prices_must_be_positive(purchase_price, now_cost):
    with pytest.raises(ValueError, match="prices must be positive"):
        selling_price(purchase_price, now_cost)
