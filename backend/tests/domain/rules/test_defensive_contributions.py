import pytest

from app.domain.rules.season_2026_27 import Position, defensive_contribution_points


@pytest.mark.parametrize(
    ("cbit", "expected"),
    [(10, 2), (9, 0), (25, 2)],
)
def test_defenders_score_at_ten_cbit(cbit, expected):
    assert defensive_contribution_points(Position.DEF, cbit, 0) == expected


def test_defender_recoveries_do_not_count():
    assert defensive_contribution_points(Position.DEF, 9, 5) == 0


@pytest.mark.parametrize(
    ("position", "cbit", "recoveries", "expected"),
    [(Position.MID, 8, 4, 2), (Position.FWD, 11, 0, 0), (Position.FWD, 6, 6, 2)],
)
def test_midfielders_and_forwards_score_at_twelve_cbirt(
    position, cbit, recoveries, expected
):
    assert defensive_contribution_points(position, cbit, recoveries) == expected


def test_goalkeepers_never_score_defensive_contributions():
    assert defensive_contribution_points(Position.GK, 30, 30) == 0


@pytest.mark.parametrize(
    ("cbit", "recoveries"),
    [(-1, 0), (0, -1)],
)
def test_negative_counts_are_rejected(cbit, recoveries):
    with pytest.raises(ValueError):
        defensive_contribution_points(Position.MID, cbit, recoveries)
