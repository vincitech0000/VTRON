from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app import analytics_alerts as alerts


class Result:
    def __init__(self, row=None, rows=None):
        self._row = row
        self._rows = rows or []

    def one(self):
        return self._row

    def __iter__(self):
        return iter(self._rows)


def owner(tenant_id):
    return {"tenant_id": str(tenant_id), "user_id": str(uuid4()), "role": "owner"}


def request(session):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))


def test_rule_validation_accepts_recipient_and_escalation_policy():
    user_a, user_b = str(uuid4()), str(uuid4())
    values = alerts._validate_alert_rule({
        "name": "Delivery failures",
        "alert_type": "delivery_failure",
        "config": {},
        "notification_user_ids": [user_a],
        "escalation_after_seconds": 900,
        "escalation_user_ids": [user_b],
    })
    assert values["notification_user_ids"] == [user_a]
    assert values["escalation_after_seconds"] == 900
    assert values["escalation_user_ids"] == [user_b]


@pytest.mark.parametrize("value", [True, 59, 604801, "300"])
def test_rule_validation_rejects_invalid_escalation_delay(value):
    with pytest.raises(HTTPException) as error:
        alerts._validate_alert_rule({
            "name": "Invalid escalation", "alert_type": "delivery_failure",
            "config": {}, "escalation_after_seconds": value,
        })
    assert error.value.status_code == 422


def test_rule_validation_requires_delay_when_escalation_recipients_are_selected():
    with pytest.raises(HTTPException) as error:
        alerts._validate_alert_rule({
            "name": "Invalid escalation", "alert_type": "delivery_failure",
            "config": {}, "escalation_user_ids": [str(uuid4())],
        })
    assert error.value.status_code == 422


def test_member_validation_rejects_inactive_or_other_tenant_member():
    member_id = uuid4()

    class Session:
        def execute(self, query, params=None):
            return Result(rows=[SimpleNamespace(user_id=member_id, status="disabled")])

    with pytest.raises(HTTPException) as error:
        alerts._validate_member_ids(Session(), uuid4(), [str(member_id)], "notification_user_ids")
    assert error.value.status_code == 422


def test_notification_dispatch_uses_selected_active_member_only(monkeypatch):
    tenant_id, owner_id, agent_id = uuid4(), uuid4(), uuid4()
    monkeypatch.delenv("SMTP_HOST", raising=False)

    class Session:
        def __init__(self):
            self.inserts = []

        def execute(self, query, params=None):
            if query.startswith("SELECT user_id,email,display_name,role,status"):
                return Result(rows=[
                    SimpleNamespace(user_id=owner_id, email="owner@example.com", role="owner", status="active"),
                    SimpleNamespace(user_id=agent_id, email="agent@example.com", role="agent", status="active"),
                ])
            if query.startswith("INSERT INTO notifications_by_tenant"):
                self.inserts.append((query, params))
            return Result()

    session = Session()
    channels = alerts._notify_owners(
        session, tenant_id, "Alert", "Body", datetime.now(timezone.utc), [str(agent_id)]
    )
    assert channels == "in_app"
    assert len(session.inserts) == 1
    assert session.inserts[0][1][1] == agent_id


def test_acknowledgement_is_idempotent_and_cancels_escalation():
    tenant_id, event_id = uuid4(), uuid4()
    occurred_at = datetime(2026, 12, 31, 10, tzinfo=timezone.utc)
    escalation_at = occurred_at + timedelta(minutes=15)

    class Session:
        def __init__(self):
            self.calls = []

        def execute(self, query, params=None):
            self.calls.append((query, params))
            if query.startswith("SELECT event_month,occurred_at"):
                return Result(row=SimpleNamespace(event_month=occurred_at.date().replace(day=1), occurred_at=occurred_at))
            if query.startswith("SELECT event_id,rule_id"):
                return Result(row=SimpleNamespace(
                    status="open", escalation_at=escalation_at,
                    occurred_at=occurred_at,
                ))
            return Result()

    session = Session()
    response = alerts.acknowledge_analytics_alert(str(event_id), request(session), owner(tenant_id))
    assert response["status"] == "acknowledged"
    assert response["changed"] is True
    assert any("SET status=%s,acknowledged_by=%s" in q for q, _ in session.calls)
    assert any(q.startswith("DELETE FROM analytics_alert_escalations_by_shard") for q, _ in session.calls)


def test_resolved_alert_cannot_be_acknowledged():
    tenant_id, event_id = uuid4(), uuid4()
    occurred_at = datetime(2026, 12, 31, 10, tzinfo=timezone.utc)

    class Session:
        def execute(self, query, params=None):
            if query.startswith("SELECT event_month,occurred_at"):
                return Result(row=SimpleNamespace(event_month=occurred_at.date().replace(day=1), occurred_at=occurred_at))
            if query.startswith("SELECT event_id,rule_id"):
                return Result(row=SimpleNamespace(status="resolved", escalation_at=None))
            return Result()

    with pytest.raises(HTTPException) as error:
        alerts.acknowledge_analytics_alert(str(event_id), request(Session()), owner(tenant_id))
    assert error.value.status_code == 409


def test_escalation_worker_notifies_once_for_open_due_event(monkeypatch):
    tenant_id, event_id = uuid4(), uuid4()
    now = datetime(2026, 12, 31, 12, tzinfo=timezone.utc)
    due_at = now - timedelta(minutes=10)
    due = SimpleNamespace(
        shard=tenant_id.int % alerts.ALERT_SHARDS,
        escalation_at=due_at,
        event_id=event_id,
        tenant_id=tenant_id,
        event_month=now.date().replace(day=1),
        occurred_at=now - timedelta(minutes=15),
    )

    class Session:
        def __init__(self):
            self.calls = []

        def execute(self, query, params=None):
            self.calls.append((query, params))
            if query.startswith("SELECT shard,escalation_at,event_id"):
                return Result(rows=[due] if params[0] == due.shard else [])
            if query.startswith("SELECT rule_id,status,title,body,rule_name"):
                return Result(row=SimpleNamespace(
                    status="open", title="Queue delay", body="Queue is delayed.",
                    rule_name="Queue delay", escalation_recipients_json="[]", escalated_at=None,
                ))
            return Result()

    notified = []
    monkeypatch.setattr(alerts, "_notify_owners", lambda *args: notified.append(args) or "in_app")
    session = Session()
    processed = alerts.process_due_alert_escalations_once(session, now=now, limit=50)
    assert processed == 1
    assert len(notified) == 1
    assert notified[0][2] == "Escalation: Queue delay"
    assert any("SET escalated_at=%s,escalation_channels=%s" in q for q, _ in session.calls)
    assert any(q.startswith("DELETE FROM analytics_alert_escalations_by_shard") for q, _ in session.calls)


def test_escalation_worker_discards_acknowledged_event_without_notifying(monkeypatch):
    tenant_id, event_id = uuid4(), uuid4()
    now = datetime(2026, 12, 31, 12, tzinfo=timezone.utc)
    due = SimpleNamespace(
        shard=tenant_id.int % alerts.ALERT_SHARDS, escalation_at=now - timedelta(minutes=2),
        event_id=event_id, tenant_id=tenant_id, event_month=now.date().replace(day=1),
        occurred_at=now - timedelta(minutes=5),
    )

    class Session:
        def __init__(self):
            self.deleted = False

        def execute(self, query, params=None):
            if query.startswith("SELECT shard,escalation_at,event_id"):
                return Result(rows=[due] if params[0] == due.shard else [])
            if query.startswith("SELECT rule_id,status,title,body,rule_name"):
                return Result(row=SimpleNamespace(status="acknowledged", escalated_at=None))
            if query.startswith("DELETE FROM analytics_alert_escalations_by_shard"):
                self.deleted = True
            return Result()

    notified = []
    monkeypatch.setattr(alerts, "_notify_owners", lambda *args: notified.append(args) or "in_app")
    session = Session()
    assert alerts.process_due_alert_escalations_once(session, now=now) == 0
    assert notified == []
    assert session.deleted
