import pytest

from app.domain.rules.season_2026_27 import Position, validate_starting_xi


def lineup(defenders, midfielders, forwards, goalkeepers=1):
    return (
        [Position.GK] * goalkeepers
        + [Position.DEF] * defenders
        + [Position.MID] * midfielders
        + [Position.FWD] * forwards
    )


@pytest.mark.parametrize(
    ("defenders", "midfielders", "forwards"),
    [
        (3, 4, 3),
        (3, 5, 2),
        (4, 3, 3),
        (4, 4, 2),
        (4, 5, 1),
        (5, 2, 3),
        (5, 3, 2),
        (5, 4, 1),
    ],
)
def test_every_legal_formation_passes(defenders, midfielders, forwards):
    assert validate_starting_xi(lineup(defenders, midfielders, forwards)) == ()
