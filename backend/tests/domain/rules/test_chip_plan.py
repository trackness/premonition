from app.domain.rules.season_2026_27 import Chip, ChipPlay, validate_chip_plan


def test_a_legal_plan_has_no_violations():
    set_one = [
        ChipPlay(Chip.WILDCARD, 3),
        ChipPlay(Chip.BENCH_BOOST, 12),
        ChipPlay(Chip.FREE_HIT, 7),
    ]
    set_two = [
        ChipPlay(Chip.WILDCARD, 22),
        ChipPlay(Chip.FREE_HIT, 30),
        ChipPlay(Chip.BENCH_BOOST, 34),
        ChipPlay(Chip.TRIPLE_CAPTAIN, 37),
    ]
    history = [ChipPlay(Chip.WILDCARD, 3)]
    active = ChipPlay(Chip.FREE_HIT, 7)
    assert validate_chip_plan(set_one) == ()
    assert validate_chip_plan(set_one + set_two) == ()
    assert validate_chip_plan([*history, active]) == ()
