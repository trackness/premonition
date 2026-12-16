from app.domain.rules.season_2026_27 import (
    Chip,
    ChipPlay,
    ViolationCode,
    validate_chip_plan,
)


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


def test_a_chip_is_used_once_per_half(codes):
    repeated = [ChipPlay(Chip.WILDCARD, 5), ChipPlay(Chip.WILDCARD, 10)]
    across_halves = [ChipPlay(Chip.WILDCARD, 5), ChipPlay(Chip.WILDCARD, 25)]
    duplicate = [ChipPlay(Chip.WILDCARD, 5), ChipPlay(Chip.WILDCARD, 5)]
    assert codes(validate_chip_plan(repeated)) == (ViolationCode.CHIP_UNAVAILABLE,)
    assert validate_chip_plan(across_halves) == ()
    assert ViolationCode.CHIP_UNAVAILABLE in codes(validate_chip_plan(duplicate))


def test_the_first_use_of_a_chip_is_judged_by_gameweek():
    (violation,) = validate_chip_plan(
        [ChipPlay(Chip.WILDCARD, 10), ChipPlay(Chip.WILDCARD, 5)]
    )
    assert violation.code == ViolationCode.CHIP_UNAVAILABLE
    assert "gameweek 10" in violation.detail


def test_one_chip_per_gameweek(codes):
    shared = [ChipPlay(Chip.BENCH_BOOST, 12), ChipPlay(Chip.TRIPLE_CAPTAIN, 12)]
    crowded = [*shared, ChipPlay(Chip.WILDCARD, 12)]
    duplicate = [ChipPlay(Chip.WILDCARD, 5), ChipPlay(Chip.WILDCARD, 5)]
    assert codes(validate_chip_plan(shared)) == (ViolationCode.ONE_CHIP_PER_GAMEWEEK,)
    assert codes(validate_chip_plan(crowded)) == (ViolationCode.ONE_CHIP_PER_GAMEWEEK,)
    assert ViolationCode.ONE_CHIP_PER_GAMEWEEK in codes(validate_chip_plan(duplicate))


def test_no_free_hit_in_gameweek_one(codes):
    assert codes(validate_chip_plan([ChipPlay(Chip.FREE_HIT, 1)])) == (
        ViolationCode.FREE_HIT_GAMEWEEK_ONE,
    )


def test_no_free_hit_in_consecutive_gameweeks_even_across_halves(codes):
    def free_hits(*gameweeks):
        return validate_chip_plan(
            [ChipPlay(Chip.FREE_HIT, gameweek) for gameweek in gameweeks]
        )

    assert codes(free_hits(19, 20)) == (ViolationCode.CONSECUTIVE_FREE_HIT,)
    assert free_hits(19, 21) == ()
    assert codes(free_hits(19, 20, 21)).count(ViolationCode.CONSECUTIVE_FREE_HIT) == 2


def test_a_play_outside_the_season_is_reported(codes):
    invalid = (ViolationCode.INVALID_GAMEWEEK,)
    assert codes(validate_chip_plan([ChipPlay(Chip.WILDCARD, 0)])) == invalid
    assert (
        codes(
            validate_chip_plan(
                [ChipPlay(Chip.FREE_HIT, 38), ChipPlay(Chip.FREE_HIT, 39)]
            )
        )
        == invalid
    )
    assert (
        codes(
            validate_chip_plan(
                [ChipPlay(Chip.WILDCARD, 39), ChipPlay(Chip.WILDCARD, 39)]
            )
        )
        == invalid * 2
    )


def test_violations_are_ordered_by_gameweek_then_code(codes):
    plan = [
        ChipPlay(Chip.WILDCARD, 40),
        ChipPlay(Chip.FREE_HIT, 21),
        ChipPlay(Chip.BENCH_BOOST, 12),
        ChipPlay(Chip.FREE_HIT, 20),
        ChipPlay(Chip.TRIPLE_CAPTAIN, 12),
        ChipPlay(Chip.FREE_HIT, 1),
    ]
    assert codes(validate_chip_plan(plan)) == (
        ViolationCode.FREE_HIT_GAMEWEEK_ONE,
        ViolationCode.ONE_CHIP_PER_GAMEWEEK,
        ViolationCode.CHIP_UNAVAILABLE,
        ViolationCode.CONSECUTIVE_FREE_HIT,
        ViolationCode.INVALID_GAMEWEEK,
    )


def test_a_gameweeks_violations_follow_the_code_order(codes):
    plan = [ChipPlay(Chip.FREE_HIT, 1), ChipPlay(Chip.WILDCARD, 1)]
    assert codes(validate_chip_plan(plan)) == (
        ViolationCode.ONE_CHIP_PER_GAMEWEEK,
        ViolationCode.FREE_HIT_GAMEWEEK_ONE,
    )
