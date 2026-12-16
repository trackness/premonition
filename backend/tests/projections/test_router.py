from datetime import UTC, datetime

import pytest

from app.fpl.models import Gameweek, Player, Team
from app.projections.models import PlayerProjection, ProjectionSource


def test_projections_are_empty_before_the_first_projection(client):
    response = client.get("/api/projections", params={"gameweek": 1})
    assert response.status_code == 200
    assert response.json() == []


@pytest.mark.parametrize("gameweek", [0, 39])
def test_projections_reject_a_gameweek_outside_the_season(client, gameweek):
    response = client.get("/api/projections", params={"gameweek": gameweek})
    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["errors"][0]["location"] == "query"
    assert response.json()["errors"][0]["pointer"] == "#/gameweek"


def test_projections_list_only_the_requested_gameweek(client, session_factory):
    now = datetime(2026, 8, 1, tzinfo=UTC)
    with session_factory.begin() as session:
        session.add(Team(id=1, name="Arsenal", short_name="ARS"))
        session.add_all(
            Gameweek(
                id=id,
                name=f"Gameweek {id}",
                deadline_time=now,
                is_current=False,
                is_next=False,
                finished=False,
                data_checked=False,
            )
            for id in (1, 2)
        )
        session.flush()
        session.add(
            Player(
                id=10,
                team_id=1,
                position=3,
                web_name="Saka",
                now_cost=100,
                status="a",
                news="",
                yellow_cards=0,
            )
        )
        session.flush()
        session.add_all(
            PlayerProjection(
                player_id=10,
                gameweek_id=gameweek_id,
                source=ProjectionSource.INTERNAL,
                p_zero=0.1,
                p_one_to_59=0.2,
                p_sixty_plus=0.7,
                expected_minutes=70.0,
                expected_points=points,
                components={},
                computed_at=now,
            )
            for gameweek_id, points in [(1, 5.5), (2, 6.5)]
        )
    assert client.get("/api/projections", params={"gameweek": 2}).json() == [
        {
            "player_id": 10,
            "gameweek_id": 2,
            "source": "internal",
            "expected_minutes": 70.0,
            "expected_points": 6.5,
        }
    ]


def test_projections_list_by_player_then_source(client, session_factory):
    now = datetime(2026, 8, 1, tzinfo=UTC)
    with session_factory.begin() as session:
        session.add(Team(id=1, name="Arsenal", short_name="ARS"))
        session.add(
            Gameweek(
                id=1,
                name="Gameweek 1",
                deadline_time=now,
                is_current=False,
                is_next=False,
                finished=False,
                data_checked=False,
            )
        )
        session.flush()
        session.add_all(
            Player(
                id=id,
                team_id=1,
                position=3,
                web_name=f"Player {id}",
                now_cost=100,
                status="a",
                news="",
                yellow_cards=0,
            )
            for id in (10, 11)
        )
        session.flush()
        session.add_all(
            PlayerProjection(
                player_id=player_id,
                gameweek_id=1,
                source=source,
                p_zero=0.1,
                p_one_to_59=0.2,
                p_sixty_plus=0.7,
                expected_minutes=70.0,
                expected_points=5.0,
                components={},
                computed_at=now,
            )
            for player_id, source in [
                (11, ProjectionSource.INTERNAL),
                (10, ProjectionSource.SOLIO),
                (10, ProjectionSource.BLEND),
            ]
        )
    response = client.get("/api/projections", params={"gameweek": 1})
    assert [(p["player_id"], p["source"]) for p in response.json()] == [
        (10, "blend"),
        (10, "solio"),
        (11, "internal"),
    ]
