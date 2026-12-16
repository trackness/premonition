import pytest

from app.domain.rules.season_2026_27 import (
    Chip,
    MyTeamPayload,
    Pick,
    Position,
    validate_my_team_payload,
)

POSITIONS = {
    1: Position.GK,
    2: Position.DEF,
    3: Position.DEF,
    4: Position.DEF,
    5: Position.DEF,
    6: Position.MID,
    7: Position.MID,
    8: Position.MID,
    9: Position.MID,
    10: Position.FWD,
    11: Position.FWD,
    12: Position.GK,
    13: Position.DEF,
    14: Position.MID,
    15: Position.FWD,
}
CAPTAIN_SLOT = 7
VICE_SLOT = 9


def picks() -> list[Pick]:
    return [
        Pick(
            element=slot,
            position=slot,
            is_captain=slot == CAPTAIN_SLOT,
            is_vice_captain=slot == VICE_SLOT,
        )
        for slot in range(1, 16)
    ]


def payload(team: list[Pick] | None = None, chip: Chip | None = None):
    return MyTeamPayload(
        picks=tuple(picks() if team is None else team),
        chip=chip,
    )


@pytest.mark.parametrize("chip", [None, Chip.TRIPLE_CAPTAIN])
def test_a_valid_team_has_no_violations(chip):
    assert validate_my_team_payload(payload(chip=chip), POSITIONS) == ()
