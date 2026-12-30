from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.analytics import campaign_delivery_analytics
from app.telemetry import (
    campaign_failure_reason_code,
    record_campaign_delivery_event,
)


class Rows:
    def __init__(self, rows=()):
        self.rows = list(rows)

    def __iter__(self):
        return iter(self.rows)

    def one(self):
        return self.rows[0] if self.rows else None


class AnalyticsSession:
    def __init__(self, tenant, events=None, campaign=None):
        self.tenant = tenant
        self.events = events or {}
        self.campaign = campaign
        self.calls = []

    def execute(self, query, params=None):
        self.calls.append((query, params))
        if "campaign_delivery_analytics_by_tenant_day" in query:
            assert params[0] == self.tenant
            return Rows(self.events.get(params[2], []))
        if "FROM campaigns_by_tenant" in query:
            assert params[0] == self.tenant
            return Rows([self.campaign] if self.campaign else [])
        raise AssertionError(f"Unexpected query: {query}")


def _request(session):
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session))
    )


def _event(campaign_id, outcome, reason_code=None):
    return SimpleNamespace(
        campaign_id=campaign_id,
        dispatch_id=uuid4(),
        outcome=outcome,
        reason_code=reason_code,
        occurred_at=datetime.now(timezone.utc),
    )


def test_campaign_delivery_analytics_returns_tenant_scoped_trends_channels_and_campaign_comparison():
    tenant, campaign_id = uuid4(), uuid4()
    events = {
        "email": [
            _event(campaign_id, "delivered"),
            _event(campaign_id, "failed", "invalid_recipient"),
        ],
        "whatsapp": [_event(campaign_id, "sent")],
    }
    session = AnalyticsSession(
        tenant,
        events,
        SimpleNamespace(name="Winter launch", channel="email"),
    )

    result = campaign_delivery_analytics(
        _request(session), 1, {"tenant_id": str(tenant)}
    )

    assert result["days"] == 1
    assert result["scanned_events"] == 3
    assert result["totals"]["sent"] == 1
    assert result["totals"]["delivered"] == 1
    assert result["totals"]["failed"] == 1
    assert result["totals"]["completed"] == 2
    assert result["totals"]["delivered_rate"] == 0.5
    assert result["series"][0]["delivered"] == 1
    assert result["series"][0]["failed"] == 1

    channels = {item["channel"]: item for item in result["channels"]}
    assert channels["email"]["delivered"] == 1
    assert channels["email"]["failed"] == 1
    assert channels["whatsapp"]["sent"] == 1

    assert result["failure_reasons"] == [
        {"reason_code": "invalid_recipient", "count": 1}
    ]
    assert result["campaigns"][0]["name"] == "Winter launch"
    assert result["campaigns"][0]["delivered_rate"] == 0.5
    assert all(params[0] == tenant for _query, params in session.calls)


def test_campaign_delivery_analytics_rejects_unbounded_daily_partition_scan():
    tenant = uuid4()
    too_many = [_event(uuid4(), "delivered") for _ in range(10001)]
    session = AnalyticsSession(tenant, {"email": too_many})

    with pytest.raises(HTTPException) as caught:
        campaign_delivery_analytics(
            _request(session), 1, {"tenant_id": str(tenant)}
        )

    assert caught.value.status_code == 413
    query, params = next(
        (query, params) for query, params in session.calls
        if "campaign_delivery_analytics_by_tenant_day" in query
        and params[2] == "email"
    )
    assert "LIMIT %s" in query
    assert params[-1] == 10001


def test_campaign_failure_reason_categories_do_not_retain_provider_text():
    assert campaign_failure_reason_code("HTTP 429 rate limited") == "rate_limited"
    assert campaign_failure_reason_code("Connection timed out") == "transient_provider_error"
    assert campaign_failure_reason_code("Mailbox not found") == "invalid_recipient"
    assert campaign_failure_reason_code("Message rejected by spam policy") == "provider_rejected"
    assert campaign_failure_reason_code("Consent was withdrawn") == "consent_not_granted"
    assert campaign_failure_reason_code("Template rejected") == "template_issue"
    assert campaign_failure_reason_code("private recipient details") == "other"


def test_campaign_delivery_telemetry_insert_is_idempotent_and_tenant_scoped():
    class Session:
        def __init__(self):
            self.calls = []

        def execute(self, query, params=None):
            self.calls.append((query, params))

    session = Session()
    tenant, campaign_id, dispatch_id = uuid4(), uuid4(), uuid4()
    occurred_at = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)

    first = record_campaign_delivery_event(
        session, tenant, campaign_id, dispatch_id, "email", "failed",
        occurred_at, "HTTP 429 rate limited",
    )
    second = record_campaign_delivery_event(
        session, tenant, campaign_id, dispatch_id, "email", "failed",
        occurred_at, "HTTP 429 rate limited",
    )

    assert first == second
    assert len(session.calls) == 2
    query, params = session.calls[0]
    assert "IF NOT EXISTS" in query
    assert params[0] == tenant
    assert params[2] == "email"
    assert params[5] == campaign_id
    assert params[6] == dispatch_id
    assert params[8] == "failed"
    assert params[9] == "rate_limited"
    assert "429" not in str(params[9])


def test_campaign_delivery_telemetry_is_best_effort_when_migration_is_missing():
    class BrokenSession:
        def execute(self, query, params=None):
            raise RuntimeError("missing analytics table")

    event_id = record_campaign_delivery_event(
        BrokenSession(),
        uuid4(), uuid4(), uuid4(), "email", "sent",
        datetime.now(timezone.utc),
    )
    assert event_id is not None
