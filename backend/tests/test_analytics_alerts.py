from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.analytics_alerts import (
    _emit_alert,
    _validate_alert_rule,
    alert_delivery_failure,
    alert_queue_delay,
    create_analytics_alert_rule,
    delete_analytics_alert_rule,
    evaluate_metric_anomaly_rules,
)


class Result:
    def __init__(self, row=None, rows=None):
        self.row = row
        self.rows = rows or []

    def one(self):
        return self.row

    def __iter__(self):
        return iter(self.rows)


class Session:
    def __init__(self, rules=None, owners=None, counts=None, previous=None):
        self.calls = []
        self.rules = rules or []
        self.owners = owners if owners is not None else [
            SimpleNamespace(user_id=uuid4(), email="owner@example.com", role="owner", status="active")
        ]
        self.counts = counts or {}
        self.previous = previous
        self.evaluated_days = set()

    def execute(self, query, params=None):
        self.calls.append((query, params))
        if "SELECT rule_id,name,alert_type,config_json,enabled,cooldown_seconds" in query:
            return Result(rows=self.rules)
        if "SELECT evaluated_at FROM analytics_alert_anomaly_evaluations_by_tenant_day" in query:
            return Result(row=SimpleNamespace(evaluated_at=datetime.now(timezone.utc)) if params[1] in self.evaluated_days else None)
        if query.startswith("INSERT INTO analytics_alert_anomaly_evaluations_by_tenant_day"):
            self.evaluated_days.add(params[1])
            return Result()
        if "SELECT last_triggered_at FROM analytics_alert_dedup_by_tenant_rule" in query:
            return Result(row=self.previous)
        if "FROM users_by_tenant" in query and query.startswith("SELECT user_id"):
            return Result(rows=self.owners)
        if "COUNT(*) AS total" in query:
            return Result(row=SimpleNamespace(total=self.counts.get(params[1], 0)))
        if "SELECT rule_id FROM analytics_alert_rules_by_tenant" in query and "LIMIT" in query:
            return Result(rows=[])
        if "SELECT rule_id FROM analytics_alert_rules_by_tenant" in query:
            return Result(row=SimpleNamespace(rule_id=params[1]))
        return Result()


def request(session):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))


def owner(tenant_id=None):
    return {
        "tenant_id": str(tenant_id or uuid4()),
        "user_id": str(uuid4()),
        "role": "owner",
    }


def rule(alert_type, config=None, cooldown_seconds=900, rule_id=None, name="Alert"):
    return SimpleNamespace(
        rule_id=rule_id or uuid4(),
        name=name,
        alert_type=alert_type,
        config_json=__import__("json").dumps(config or {}),
        enabled=True,
        cooldown_seconds=cooldown_seconds,
    )


def test_rule_validation_checks_alert_type_and_metric_allowlist():
    with pytest.raises(HTTPException) as unknown:
        _validate_alert_rule({"name": "bad", "alert_type": "arbitrary_query", "config": {}})
    assert unknown.value.status_code == 422
    with pytest.raises(HTTPException) as malformed:
        _validate_alert_rule({"name": "bad", "alert_type": {"$where": "1=1"}, "config": {}})
    assert malformed.value.status_code == 422

    with pytest.raises(HTTPException) as metric:
        _validate_alert_rule({
            "name": "unsafe", "alert_type": "metric_anomaly",
            "config": {"metric": "SELECT *", "baseline_days": 7},
        })
    assert metric.value.status_code == 422

    values = _validate_alert_rule({
        "name": "Contact spike", "alert_type": "metric_anomaly",
        "config": {
            "metric": "contacts_created", "baseline_days": 7,
            "threshold_percent": 75, "direction": "increase", "minimum_baseline": 4,
        },
        "cooldown_seconds": 1800,
    })
    assert values["config"]["metric"] == "contacts_created"
    assert values["cooldown_seconds"] == 1800


def test_create_alert_rule_persists_tenant_rule_and_discovery_index():
    tenant_id = uuid4()
    session = Session()
    result = create_analytics_alert_rule(
        request(session),
        {
            "name": "Queue over 5 minutes",
            "alert_type": "queue_delay",
            "config": {"threshold_seconds": 300},
        },
        owner(tenant_id),
    )
    assert result["rule_id"]
    assert result["config"] == {"threshold_seconds": 300}
    inserts = [(query, params) for query, params in session.calls if query.startswith("INSERT INTO")]
    assert len(inserts) == 4
    assert "analytics_alert_rules_by_tenant" in inserts[0][0]
    assert inserts[0][1][0] == tenant_id
    assert "analytics_alert_rule_tenants_by_shard" in inserts[1][0]
    assert inserts[1][1][1] == tenant_id
    assert "analytics_alert_audit_by_tenant_event" in inserts[2][0]
    assert "analytics_alert_audit_by_tenant_month" in inserts[3][0]


def test_delivery_failure_creates_in_app_owner_notifications_and_alert_record():
    tenant_id, report_id, run_id = uuid4(), uuid4(), uuid4()
    session = Session(rules=[rule("delivery_failure")])
    alert_delivery_failure(
        session, tenant_id, report_id, run_id, "Weekly report", "smtp_connection",
        now=datetime(2026, 12, 31, tzinfo=timezone.utc),
    )
    queries = [query for query, _ in session.calls]
    assert any(query.startswith("INSERT INTO notifications_by_tenant") for query in queries)
    assert any(query.startswith("INSERT INTO notifications_by_id") for query in queries)
    assert any(query.startswith("INSERT INTO analytics_alert_events_by_tenant_month") for query in queries)
    assert any(query.startswith("INSERT INTO analytics_alert_dedup_by_tenant_rule") for query in queries)


def test_queue_delay_only_fires_after_configured_threshold():
    tenant_id = uuid4()
    alert_rule = rule("queue_delay", {"threshold_seconds": 600})
    session = Session(rules=[alert_rule])
    now = datetime(2026, 12, 31, tzinfo=timezone.utc)
    alert_queue_delay(session, tenant_id, 599, now=now)
    assert not any("analytics_alert_events_by_tenant_month" in query for query, _ in session.calls)
    alert_queue_delay(session, tenant_id, 600, now=now)
    assert any("analytics_alert_events_by_tenant_month" in query for query, _ in session.calls)


def test_alert_cooldown_suppresses_repeated_fingerprint(monkeypatch):
    now = datetime(2026, 12, 31, tzinfo=timezone.utc)
    session = Session(previous=SimpleNamespace(last_triggered_at=now - timedelta(seconds=30)))
    notified = []
    monkeypatch.setattr("app.analytics_alerts._notify_owners", lambda *args: notified.append(args) or "in_app")
    event = _emit_alert(
        session, uuid4(),
        {"rule_id": uuid4(), "name": "Test", "alert_type": "queue_delay", "cooldown_seconds": 300},
        "same-fingerprint", "Alert", "Body", now=now,
    )
    assert event is None
    assert notified == []


def test_metric_anomaly_compares_completed_day_to_prior_baseline():
    tenant_id = uuid4()
    now = datetime(2026, 12, 31, 12, tzinfo=timezone.utc)
    observed_day = date(2026, 12, 30)
    baseline_days = [observed_day - timedelta(days=offset) for offset in (1, 2, 3)]
    counts = {day: 10 for day in baseline_days}
    counts[observed_day] = 30
    session = Session(rules=[rule(
        "metric_anomaly",
        {
            "metric": "contacts_created",
            "baseline_days": 3,
            "threshold_percent": 50,
            "direction": "increase",
            "minimum_baseline": 5,
        },
    )], counts=counts)
    evaluate_metric_anomaly_rules(session, tenant_id, now=now)
    evaluate_metric_anomaly_rules(session, tenant_id, now=now + timedelta(hours=1))
    event_calls = [params for query, params in session.calls if query.startswith("INSERT INTO analytics_alert_events_by_tenant_month")]
    assert len(event_calls) == 1
    assert event_calls[0][7] == "warning"
    assert event_calls[0][11] == "30"
    assert event_calls[0][12] == "15.0"

def test_delivery_retry_for_same_report_respects_cooldown():
    tenant_id, report_id = uuid4(), uuid4()
    now = datetime(2026, 12, 31, tzinfo=timezone.utc)
    session = Session(
        rules=[rule("delivery_failure", cooldown_seconds=900)],
        previous=SimpleNamespace(last_triggered_at=now - timedelta(seconds=60)),
    )
    alert_delivery_failure(
        session, tenant_id, report_id, uuid4(), "Weekly report", "smtp_connection", now=now
    )
    assert not any(
        query.startswith("INSERT INTO analytics_alert_events_by_tenant_month")
        or query.startswith("INSERT INTO notifications_by_tenant")
        for query, _ in session.calls
    )


def test_deleting_last_alert_rule_removes_tenant_discovery_index():
    tenant_id, rule_id = uuid4(), uuid4()
    session = Session()
    result = delete_analytics_alert_rule(
        str(rule_id), request(session), owner(tenant_id)
    )
    assert result["deleted"] is True
    assert any(
        query.startswith("DELETE FROM analytics_alert_rules_by_tenant")
        for query, _ in session.calls
    )
    assert any(
        query.startswith("DELETE FROM analytics_alert_rule_tenants_by_shard")
        for query, _ in session.calls
    )
