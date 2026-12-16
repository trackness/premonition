from app.domain.rules.season_2026_27 import GameweekStatus, gameweek_status


def test_a_gameweek_is_finalized_only_once_data_is_checked():
    assert gameweek_status(data_checked=False) is GameweekStatus.PROVISIONAL
    assert gameweek_status(data_checked=True) is GameweekStatus.FINALIZED
