from app.automation.models import RuleAction, ScheduledRule


def test_scheduled_rules_are_empty_before_the_first_rule(client):
    response = client.get("/api/automation/rules")
    assert response.status_code == 200
    assert response.json() == []


def test_scheduled_rules_list_in_creation_order(client, session_factory):
    with session_factory.begin() as session:
        session.add_all(
            [
                ScheduledRule(offset_minutes=120, action=RuleAction.SYNC, enabled=True),
                ScheduledRule(
                    offset_minutes=30, action=RuleAction.SOLVE, enabled=False
                ),
            ]
        )
    assert client.get("/api/automation/rules").json() == [
        {"id": 1, "offset_minutes": 120, "action": "sync", "enabled": True},
        {"id": 2, "offset_minutes": 30, "action": "solve", "enabled": False},
    ]
