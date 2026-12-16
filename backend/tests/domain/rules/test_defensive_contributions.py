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
