import pytest

from app.domain.rules.season_2026_27 import BpsEvents, rebalanced_bps


@pytest.mark.parametrize(("cbi", "expected"), [(2, 0), (3, 1), (8, 2)])
def test_cbi_earns_one_bps_per_three_actions(cbi, expected):
    assert rebalanced_bps(BpsEvents(cbi=cbi)) == expected


def test_being_tackled_costs_nothing():
    assert rebalanced_bps(BpsEvents(times_tackled=5)) == 0
