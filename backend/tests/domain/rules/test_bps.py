import pytest

from app.domain.rules.season_2026_27 import BpsEvents, rebalanced_bps


@pytest.mark.parametrize(("cbi", "expected"), [(2, 0), (3, 1), (8, 2)])
def test_cbi_earns_one_bps_per_three_actions(cbi, expected):
    assert rebalanced_bps(BpsEvents(cbi=cbi)) == expected


def test_being_tackled_costs_nothing():
    assert rebalanced_bps(BpsEvents(times_tackled=5)) == 0


def test_saves_earn_two_plus_inside_box_and_big_chance():
    events = BpsEvents(saves=3, saves_inside_box=2, big_chance_saves=1)
    assert rebalanced_bps(events) == 9


def test_a_penalty_save_is_worth_eight():
    assert rebalanced_bps(BpsEvents(penalty_saves=1)) == 8
