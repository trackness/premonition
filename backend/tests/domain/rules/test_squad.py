from app.domain.rules.season_2026_27 import Position, SquadPlayer, validate_squad


def make_squad(gk=2, defenders=5, midfielders=5, forwards=3, clubs=8):
    positions = (
        [Position.GK] * gk
        + [Position.DEF] * defenders
        + [Position.MID] * midfielders
        + [Position.FWD] * forwards
    )
    return [
        SquadPlayer(player_id=index + 1, position=position, club_id=index % clubs + 1)
        for index, position in enumerate(positions)
    ]


def test_a_legal_squad_has_no_violations():
    assert validate_squad(make_squad()) == ()
