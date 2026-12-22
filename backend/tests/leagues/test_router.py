from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.fpl.freshness import Collection
from app.leagues.models import League, LeagueType
from app.sync.models import CollectorSnapshot, CollectorStatus


@pytest.mark.usefixtures("reversed_reads")
def test_selecting_a_listed_league_makes_it_the_only_selected_one(app, session_factory):
    listed = [80_000_001, 80_000_002, 80_000_003]
    with session_factory.begin() as session:
        session.add_all(
            League(
                id=id,
                name=name,
                league_type=LeagueType.CLASSIC,
                selected=False,
                member_count=20,
                entry_rank=3,
            )
            # By name, the order differs from the order by id, which is the listed one.
            for id, name in zip(listed, ["Work", "Family", "Pub"], strict=True)
        )

    every_row = set(Collection)
    # The standings and rival chips are those of the selected league: there are none
    # while no league is selected.
    other_rows = every_row - {Collection.LEAGUE_STANDINGS, Collection.RIVAL_CHIPS}

    def select_over_the_rows(league_id):
        """Select over the rows there can be, and say what is selected and left."""
        with session_factory.begin() as session:
            selected = session.scalar(select(League.id).where(League.selected))
            for name in every_row if selected else other_rows:
                session.merge(
                    CollectorSnapshot(
                        name=name,
                        fetched_at=datetime(2026, 12, 23, 9, 0, tzinfo=UTC),
                        expires_at=None,
                        status=CollectorStatus.OK,
                        detail=None,
                    )
                )
        response = client.put(f"/api/fpl/leagues/{league_id}/selected")
        items = client.get("/api/fpl/leagues").json()["items"]
        with session_factory() as session:
            rows = set(session.scalars(select(CollectorSnapshot.name)))
        return (
            "done" if response.is_success else response.status_code,
            [(item["id"], item["selected"]) for item in items],
            rows,
        )

    def only(selected):
        return [(id, id == selected) for id in listed]

    with TestClient(app) as client:
        first = ("done", only(80_000_002), other_rows)
        assert select_over_the_rows(80_000_002) == first
        # The same again, then another in its place.
        same = ("done", only(80_000_002), every_row)
        assert select_over_the_rows(80_000_002) == same
        other = ("done", only(80_000_003), other_rows)
        assert select_over_the_rows(80_000_003) == other
        # A public league of the entry, which is not in the list.
        assert select_over_the_rows(80_000_017) == (404, only(80_000_003), every_row)

    path = app.openapi()["paths"]["/api/fpl/leagues/{league_id}/selected"]
    assert "404" in path["put"]["responses"]


def test_a_league_id_beyond_what_the_database_can_hold_is_not_listed(app):
    # An unhandled exception is then answered, as a server does it.
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.put(f"/api/fpl/leagues/{2**63}/selected")

    assert response.status_code == 404
    assert response.headers["content-type"] == "application/problem+json"
