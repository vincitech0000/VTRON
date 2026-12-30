from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app import analytics_alerts as alerts


class Result:
    def __init__(self, row=None, rows=None):
        self.row = row
        self.rows = rows or []

    def one(self):
        return self.row

    def __iter__(self):
        return iter(self.rows)


def owner(tenant_id):
    return {"tenant_id": str(tenant_id), "user_id": str(uuid4()), "role": "owner"}


def request(session):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))


def test_rule_validation_defaults_and_bounds_sla_targets():
    values = alerts._validate_alert_rule({
        "name": "Queue alert", "alert_type": "queue_delay",
        "config": {"threshold_seconds": 300},
    })
    assert values["ack_sla_seconds"] == 900
    assert values["resolution_sla_seconds"] == 3600

    custom = alerts._validate_alert_rule({
        "name": "Queue alert", "alert_type": "queue_delay",
        "config": {"threshold_seconds": 300},
        "ack_sla_seconds": 120, "resolution_sla_seconds": 7200,
    })
    assert custom["ack_sla_seconds"] == 120
    assert custom["resolution_sla_seconds"] == 7200


@pytest.mark.parametrize("field,value", [
    ("ack_sla_seconds", True),
    ("ack_sla_seconds", 59),
    ("ack_sla_seconds", 604801),
    ("resolution_sla_seconds", "3600"),
    ("resolution_sla_seconds", 30),
])
def test_rule_validation_rejects_invalid_sla_targets(field, value):
    with pytest.raises(HTTPException) as error:
        alerts._validate_alert_rule({
            "name": "Bad SLA", "alert_type": "delivery_failure", "config": {},
            field: value,
        })
    assert error.value.status_code == 422


def test_acknowledgement_and_resolution_sla_metrics_count_met_breached_and_pending():
    now = datetime(2026, 12, 31, 12, tzinfo=timezone.utc)
    created = now - timedelta(hours=2)
    events = [
        {
            "_occurred_at": created, "ack_sla_seconds": 600, "resolution_sla_seconds": 3600,
            "acknowledged_at": created + timedelta(seconds=300),
            "resolved_at": created + timedelta(seconds=1800),
            "status": "resolved", "alert_type": "queue_delay",
            "escalation_at": None, "escalated_at": None,
        },
        {
            "_occurred_at": created, "ack_sla_seconds": 600, "resolution_sla_seconds": 3600,
            "acknowledged_at": created + timedelta(seconds=1200),
            "resolved_at": created + timedelta(seconds=7200),
            "status": "resolved", "alert_type": "delivery_failure",
            "escalation_at": None, "escalated_at": None,
        },
        {
            "_occurred_at": now - timedelta(minutes=30), "ack_sla_seconds": 600, "resolution_sla_seconds": 3600,
            "acknowledged_at": None, "resolved_at": None,
            "status": "open", "alert_type": "queue_delay",
            "escalation_at": None, "escalated_at": None,
        },
        {
            "_occurred_at": now - timedelta(seconds=500), "ack_sla_seconds": 600,
            "resolution_sla_seconds": 3600, "acknowledged_at": None, "resolved_at": None,
            "status": "open", "alert_type": "metric_anomaly",
            "escalation_at": None, "escalated_at": None,
        },
    ]

    summary = alerts.build_alert_analytics(events, now, 30)

    assert summary["total_alerts"] == 4
    assert summary["status_counts"] == {"open": 2, "acknowledged": 0, "resolved": 2}
    assert summary["acknowledgement_sla"]["met"] == 1
    assert summary["acknowledgement_sla"]["breached"] == 2
    assert summary["acknowledgement_sla"]["pending"] == 1
    assert summary["acknowledgement_sla"]["compliance_percent"] == 33.3
    assert summary["resolution_sla"]["met"] == 1
    assert summary["resolution_sla"]["breached"] == 1
    assert summary["resolution_sla"]["pending"] == 2


def test_escalation_metrics_measure_delay_from_due_time_and_cancelled_events():
    now = datetime(2026, 12, 31, 12, tzinfo=timezone.utc)
    created = now - timedelta(minutes=30)
    due = created + timedelta(minutes=10)
    events = [
        {
            "_occurred_at": created, "status": "open", "alert_type": "queue_delay",
            "ack_sla_seconds": 900, "resolution_sla_seconds": 3600,
            "acknowledged_at": None, "resolved_at": None,
            "escalation_at": due, "escalated_at": due + timedelta(seconds=20),
        },
        {
            "_occurred_at": created, "status": "acknowledged", "alert_type": "delivery_failure",
            "ack_sla_seconds": 900, "resolution_sla_seconds": 3600,
            "acknowledged_at": created + timedelta(minutes=1), "resolved_at": None,
            "escalation_at": due, "escalated_at": None,
        },
        {
            "_occurred_at": created, "status": "open", "alert_type": "metric_anomaly",
            "ack_sla_seconds": 900, "resolution_sla_seconds": 3600,
            "acknowledged_at": None, "resolved_at": None,
            "escalation_at": now + timedelta(minutes=5), "escalated_at": None,
        },
    ]
    summary = alerts.build_alert_analytics(events, now, 30)
    assert summary["escalation"]["scheduled"] == 3
    assert summary["escalation"]["sent"] == 1
    assert summary["escalation"]["cancelled_before_send"] == 1
    assert summary["escalation"]["pending"] == 1
    assert summary["escalation"]["average_dispatch_delay_seconds"] == 20


def test_event_insert_snapshots_sla_targets_and_writes_creation_audit(monkeypatch):
    tenant_id, rule_id = uuid4(), uuid4()
    now = datetime(2026, 12, 31, 12, tzinfo=timezone.utc)

    class Session:
        def __init__(self):
            self.calls = []

        def execute(self, query, params=None):
            self.calls.append((query, params))
            return Result()

    session = Session()
    monkeypatch.setattr(alerts, "_notify_owners", lambda *args: "in_app")
    event_id = alerts._emit_alert(
        session, tenant_id,
        {
            "rule_id": rule_id, "name": "Queue", "alert_type": "queue_delay",
            "cooldown_seconds": 300, "notification_user_ids": [],
            "escalation_after_seconds": None, "escalation_user_ids": [],
            "ack_sla_seconds": 120, "resolution_sla_seconds": 2400,
        },
        "queue-delay", "Queue is delayed", "Body", now=now,
    )
    event_insert = next(params for query, params in session.calls if query.startswith("INSERT INTO analytics_alert_events_by_tenant_month"))
    assert event_insert[3] == event_id
    assert event_insert[-2:] == (120, 2400)
    assert any(query.startswith("INSERT INTO analytics_alert_audit_by_tenant_event") for query, _ in session.calls)
    assert any(query.startswith("INSERT INTO analytics_alert_audit_by_tenant_month") for query, _ in session.calls)


def test_audit_writer_stores_both_event_timeline_and_workspace_feed():
    tenant_id, event_id, rule_id, actor_id = uuid4(), uuid4(), uuid4(), uuid4()
    now = datetime(2026, 12, 31, 12, tzinfo=timezone.utc)

    class Session:
        def __init__(self):
            self.calls = []

        def execute(self, query, params=None):
            self.calls.append((query, params))
            return Result()

    session = Session()
    audit_id = alerts._write_alert_audit(
        session, tenant_id, now.date().replace(day=1), now, "acknowledged",
        event_id=event_id, rule_id=rule_id, actor_id=actor_id, status="acknowledged",
    )
    assert audit_id
    assert len(session.calls) == 2
    assert "analytics_alert_audit_by_tenant_event" in session.calls[0][0]
    assert session.calls[0][1][1] == event_id
    assert "analytics_alert_audit_by_tenant_month" in session.calls[1][0]
    assert session.calls[1][1][4] == event_id


def test_event_audit_endpoint_is_tenant_scoped_and_returns_timeline():
    tenant_id, event_id = uuid4(), uuid4()
    now = datetime(2026, 12, 31, 12, tzinfo=timezone.utc)
    audit = SimpleNamespace(
        audit_id=uuid4(), event_id=event_id, rule_id=uuid4(), action="alert_created",
        actor_id=None, status="open", occurred_at=now, details_json='{"severity":"warning"}',
    )

    class Session:
        def execute(self, query, params=None):
            if query.startswith("SELECT event_month,occurred_at"):
                assert params == (tenant_id, event_id)
                return Result(row=SimpleNamespace(event_month=now.date().replace(day=1), occurred_at=now))
            if query.startswith("SELECT audit_id,event_id"):
                assert params[0:2] == (tenant_id, event_id)
                return Result(rows=[audit])
            return Result()

    result = alerts.get_analytics_alert_event_audit(
        str(event_id), request(Session()), owner(tenant_id)
    )
    assert result["items"][0]["action"] == "alert_created"
    assert result["items"][0]["details"] == {"severity": "warning"}


def test_directly_resolved_alert_without_acknowledgement_misses_ack_sla():
    now = datetime(2026, 12, 31, 12, tzinfo=timezone.utc)
    created = now - timedelta(minutes=2)
    event = {
        "_occurred_at": created,
        "ack_sla_seconds": 900,
        "resolution_sla_seconds": 3600,
        "acknowledged_at": None,
        "resolved_at": created + timedelta(seconds=60),
        "status": "resolved",
        "alert_type": "delivery_failure",
        "escalation_at": None,
        "escalated_at": None,
    }
    summary = alerts.build_alert_analytics([event], now, 7)
    assert summary["acknowledgement_sla"]["breached"] == 1
    assert summary["acknowledgement_sla"]["pending"] == 0
    assert summary["resolution_sla"]["met"] == 1
