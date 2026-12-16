import pytest

from app.domain.rules.season_2026_27 import (
    GameweekStatus,
    gameweek_status,
    yellow_card_risk,
)


def test_a_gameweek_is_finalized_only_once_data_is_checked():
    assert gameweek_status(data_checked=False) is GameweekStatus.PROVISIONAL
    assert gameweek_status(data_checked=True) is GameweekStatus.FINALIZED


@pytest.mark.parametrize("yellow_cards", range(16))
def test_four_nine_and_fourteen_yellows_carry_risk(yellow_cards):
    assert yellow_card_risk(yellow_cards) is (yellow_cards in {4, 9, 14})
