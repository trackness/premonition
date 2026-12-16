from datetime import UTC, datetime, tzinfo

import pytest

from app.domain.rules.season_2026_27 import (
    GameweekStatus,
    finalization_time,
    gameweek_status,
    provisional_bonus_available,
    yellow_card_risk,
)


def test_a_gameweek_is_finalized_only_once_data_is_checked():
    assert gameweek_status(data_checked=False) is GameweekStatus.PROVISIONAL
    assert gameweek_status(data_checked=True) is GameweekStatus.FINALIZED


@pytest.mark.parametrize("yellow_cards", range(16))
def test_four_nine_and_fourteen_yellows_carry_risk(yellow_cards):
    assert yellow_card_risk(yellow_cards) is (yellow_cards in {4, 9, 14})


@pytest.mark.parametrize(
    ("match_minute", "expected"), [(19, False), (20, True), (90, True)]
)
def test_provisional_bonus_shows_from_minute_twenty(match_minute, expected):
    assert provisional_bonus_available(match_minute) is expected


@pytest.mark.parametrize(
    ("final_match_end", "expected"),
    [
        (
            datetime(2026, 12, 20, 22, 0, tzinfo=UTC),
            datetime(2026, 12, 21, 9, 0, tzinfo=UTC),
        ),
        (
            datetime(2026, 8, 22, 21, 30, tzinfo=UTC),
            datetime(2026, 8, 23, 8, 0, tzinfo=UTC),
        ),
        (
            datetime(2026, 12, 21, 7, 0, tzinfo=UTC),
            datetime(2026, 12, 21, 9, 0, tzinfo=UTC),
        ),
        (
            datetime(2026, 12, 21, 9, 0, tzinfo=UTC),
            datetime(2026, 12, 22, 9, 0, tzinfo=UTC),
        ),
        (
            datetime(2027, 3, 27, 22, 0, tzinfo=UTC),
            datetime(2027, 3, 28, 8, 0, tzinfo=UTC),
        ),
        (
            datetime(2026, 10, 24, 21, 0, tzinfo=UTC),
            datetime(2026, 10, 25, 9, 0, tzinfo=UTC),
        ),
    ],
)
def test_finalization_is_the_next_nine_am_uk_time(final_match_end, expected):
    result = finalization_time(final_match_end)

    assert result == expected
    assert result.utcoffset() == UTC.utcoffset(None)


class NoOffset(tzinfo):
    def utcoffset(self, dt):
        return None

    def dst(self, dt):
        return None

    def tzname(self, dt):
        return None


@pytest.mark.parametrize(
    "final_match_end",
    [datetime(2026, 12, 20, 22, 0), datetime(2026, 12, 20, 22, 0, tzinfo=NoOffset())],
)
def test_finalization_needs_an_aware_time(final_match_end):
    with pytest.raises(ValueError, match="final_match_end must be timezone-aware"):
        finalization_time(final_match_end)
