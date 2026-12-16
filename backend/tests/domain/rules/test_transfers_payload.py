import pytest

from app.domain.rules.season_2026_27 import (
    Chip,
    Transfer,
    TransfersPayload,
    ViolationCode,
    validate_transfers_payload,
)

NEXT_GAMEWEEK = 10


TRANSFERS = (
    Transfer(element_in=11, element_out=21, purchase_price=60, selling_price=55),
    Transfer(element_in=12, element_out=22, purchase_price=45, selling_price=45),
)


def payload(
    event: int = NEXT_GAMEWEEK,
    transfers: tuple[Transfer, ...] = TRANSFERS,
    chip: Chip | None = None,
):
    return TransfersPayload(entry=1, event=event, transfers=transfers, chip=chip)


@pytest.mark.parametrize("chip", [None, Chip.WILDCARD])
def test_a_valid_batch_has_no_violations(chip):
    assert validate_transfers_payload(payload(chip=chip), NEXT_GAMEWEEK) == ()


def codes(violations):
    return {violation.code for violation in violations}


def test_the_batch_targets_the_next_gameweek():
    violations = validate_transfers_payload(
        payload(event=NEXT_GAMEWEEK + 1), NEXT_GAMEWEEK
    )

    assert codes(violations) == {ViolationCode.WRONG_GAMEWEEK}


def test_only_wildcard_or_free_hit_ride_on_transfers():
    violations = validate_transfers_payload(
        payload(chip=Chip.BENCH_BOOST), NEXT_GAMEWEEK
    )

    assert codes(violations) == {ViolationCode.CHIP_NOT_ALLOWED}


def test_a_batch_needs_a_transfer():
    violations = validate_transfers_payload(payload(transfers=()), NEXT_GAMEWEEK)

    assert codes(violations) == {ViolationCode.NO_TRANSFERS}


@pytest.mark.parametrize(
    "transfers",
    [
        (
            Transfer(
                element_in=11, element_out=21, purchase_price=60, selling_price=55
            ),
            Transfer(
                element_in=11, element_out=22, purchase_price=60, selling_price=45
            ),
        ),
        (
            Transfer(
                element_in=11, element_out=21, purchase_price=60, selling_price=55
            ),
            Transfer(
                element_in=12, element_out=11, purchase_price=45, selling_price=45
            ),
        ),
    ],
)
def test_no_player_moves_twice(transfers):
    violations = validate_transfers_payload(payload(transfers=transfers), NEXT_GAMEWEEK)

    assert codes(violations) == {ViolationCode.DUPLICATE_PLAYER}


@pytest.mark.parametrize(
    "bad",
    [
        Transfer(element_in=13, element_out=23, purchase_price=0, selling_price=50),
        Transfer(element_in=13, element_out=23, purchase_price=50, selling_price=-5),
    ],
)
def test_prices_are_positive_tenths(bad):
    violations = validate_transfers_payload(
        payload(transfers=(*TRANSFERS, bad)), NEXT_GAMEWEEK
    )

    assert codes(violations) == {ViolationCode.INVALID_PRICE}


def test_transfer_violations_follow_the_code_order():
    violations = validate_transfers_payload(
        payload(
            event=NEXT_GAMEWEEK + 1,
            transfers=(Transfer(11, 21, 60, 55), Transfer(11, 22, 60, 45)),
        ),
        NEXT_GAMEWEEK,
    )

    assert tuple(violation.code for violation in violations) == (
        ViolationCode.DUPLICATE_PLAYER,
        ViolationCode.WRONG_GAMEWEEK,
    )


def test_repeated_players_are_reported_by_id():
    violations = validate_transfers_payload(
        payload(
            transfers=(
                Transfer(30, 21, 60, 55),
                Transfer(30, 20, 60, 45),
                Transfer(12, 20, 45, 45),
            )
        ),
        NEXT_GAMEWEEK,
    )

    assert [violation.detail for violation in violations] == [
        "player 20 moves 2 times",
        "player 30 moves 2 times",
    ]
