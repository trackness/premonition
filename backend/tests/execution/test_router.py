from datetime import UTC, datetime

import pytest

from app.execution.models import ExecutionAudit, ExecutionOutcome
from app.fpl.models import Gameweek


def test_the_execution_audit_is_empty_before_the_first_execution(client):
    response = client.get("/api/execution/audit")
    assert response.status_code == 200
    assert response.json() == []


def test_the_execution_audit_lists_the_newest_first_up_to_the_limit(
    client, session_factory
):
    created = datetime(2026, 8, 1, tzinfo=UTC)
    with session_factory.begin() as session:
        session.add(
            Gameweek(
                id=1,
                name="Gameweek 1",
                deadline_time=created,
                is_current=False,
                is_next=False,
                finished=False,
                data_checked=False,
            )
        )
        session.flush()
        session.add_all(
            ExecutionAudit(
                idempotency_key=f"key-{n}",
                gameweek_id=1,
                remote_user=None,
                dry_run=True,
                transfers_payload=None,
                my_team_payload=None,
                expected_state_hash="0" * 64,
                outcome=ExecutionOutcome.DRY_RUN,
                detail=None,
                created_at=created,
            )
            for n in range(3)
        )
    response = client.get("/api/execution/audit", params={"limit": 2})
    assert [entry["id"] for entry in response.json()] == [3, 2]
    assert response.json()[0] == {
        "id": 3,
        "idempotency_key": "key-2",
        "gameweek_id": 1,
        "remote_user": None,
        "dry_run": True,
        "outcome": "dry_run",
        "detail": None,
        "created_at": "2026-08-01T00:00:00Z",
    }


@pytest.mark.parametrize("limit", [0, 101])
def test_the_execution_audit_rejects_a_limit_outside_1_to_100(client, limit):
    response = client.get("/api/execution/audit", params={"limit": limit})
    assert response.status_code == 422
    assert response.json()["errors"][0]["pointer"] == "#/limit"


def test_the_execution_audit_lists_fifty_by_default(client, session_factory):
    created = datetime(2026, 8, 1, tzinfo=UTC)
    with session_factory.begin() as session:
        session.add(
            Gameweek(
                id=1,
                name="Gameweek 1",
                deadline_time=created,
                is_current=False,
                is_next=False,
                finished=False,
                data_checked=False,
            )
        )
        session.flush()
        session.add_all(
            ExecutionAudit(
                idempotency_key=f"key-{n}",
                gameweek_id=1,
                remote_user=None,
                dry_run=True,
                transfers_payload=None,
                my_team_payload=None,
                expected_state_hash="0" * 64,
                outcome=ExecutionOutcome.DRY_RUN,
                detail=None,
                created_at=created,
            )
            for n in range(51)
        )
    ids = [entry["id"] for entry in client.get("/api/execution/audit").json()]
    assert len(ids) == 50
    assert ids[0] == 51
