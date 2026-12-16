import pytest

from app.domain.rules.season_2026_27 import (
    BpsEvents,
    BpsWeights,
    MatchBps,
    match_bonus,
    rebalanced_bps,
)


@pytest.mark.parametrize(("cbi", "expected"), [(2, 0), (3, 1), (8, 2)])
def test_cbi_earns_one_bps_per_three_actions(cbi, expected):
    assert rebalanced_bps(BpsEvents(cbi=cbi)) == expected


def test_being_tackled_costs_nothing():
    assert rebalanced_bps(BpsEvents(times_tackled=5)) == 0


def test_being_tackled_scores_by_the_given_weight():
    weights = BpsWeights(times_tackled=-1)
    assert rebalanced_bps(BpsEvents(times_tackled=5), weights) == -5


def test_saves_earn_two_plus_inside_box_and_big_chance():
    events = BpsEvents(saves=3, saves_inside_box=2, big_chance_saves=1)
    assert rebalanced_bps(events) == 9


def test_a_penalty_save_is_worth_eight():
    assert rebalanced_bps(BpsEvents(penalty_saves=1)) == 8


def test_top_three_get_three_two_one():
    players = [
        MatchBps(player_id=1, minutes=90, bps=40),
        MatchBps(player_id=2, minutes=90, bps=30),
        MatchBps(player_id=3, minutes=90, bps=20),
        MatchBps(player_id=4, minutes=90, bps=10),
    ]
    assert match_bonus(players) == {1: 3, 2: 2, 3: 1}


@pytest.mark.parametrize(
    ("scores", "expected"),
    [
        ([30, 30, 20], [3, 3, 1]),
        ([30, 20, 20, 10], [3, 2, 2]),
        ([30, 30, 30, 20], [3, 3, 3]),
    ],
)
def test_ties_share_the_higher_bonus(scores, expected):
    players = [
        MatchBps(player_id=index, minutes=90, bps=bps)
        for index, bps in enumerate(scores)
    ]
    want = {index: bonus for index, bonus in enumerate(expected)}
    assert match_bonus(players) == want
    assert match_bonus(reversed(players)) == want


def test_players_who_did_not_appear_get_no_bonus():
    players = [
        MatchBps(player_id=1, minutes=0, bps=50),
        MatchBps(player_id=2, minutes=90, bps=40),
        MatchBps(player_id=3, minutes=12, bps=30),
        MatchBps(player_id=4, minutes=90, bps=20),
        MatchBps(player_id=5, minutes=90, bps=10),
    ]
    assert match_bonus(players) == {2: 3, 3: 2, 4: 1}


@pytest.mark.parametrize(
    "field",
    [
        "cbi",
        "times_tackled",
        "saves",
        "saves_inside_box",
        "big_chance_saves",
        "penalty_saves",
    ],
)
def test_negative_event_counts_are_rejected(field):
    with pytest.raises(ValueError, match="event counts must not be negative"):
        rebalanced_bps(BpsEvents(**{field: -1}))


def test_negative_minutes_are_rejected():
    with pytest.raises(ValueError, match="minutes must not be negative"):
        match_bonus([MatchBps(player_id=1, minutes=-1, bps=10)])


def test_a_player_listed_twice_is_rejected():
    players = [MatchBps(1, 90, 30), MatchBps(1, 90, 20)]
    with pytest.raises(ValueError, match="player 1 is listed more than once"):
        match_bonus(players)
