from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.analytics import customer_lifecycle_analytics
from app.telemetry import record_customer_lifecycle_event


class Rows:
    def __init__(self, rows=()):
        self.rows = list(rows)

    def __iter__(self):
        return iter(self.rows)

    def one(self):
        return self.rows[0] if self.rows else None


def _request(session):
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session))
    )


def _month_offset(value, offset):
    index = value.year * 12 + value.month - 1 + offset
    return datetime(index // 12, index % 12 + 1, 1, tzinfo=timezone.utc).date()


class LifecycleAnalyticsSession:
    def __init__(self, tenant, events_by_month=None, segments=None):
        self.tenant = tenant
        self.events_by_month = events_by_month or {}
        self.segments = segments or []
        self.calls = []

    def execute(self, query, params=None):
        self.calls.append((query, params))
        if "customer_lifecycle_events_by_tenant_month" in query:
            assert params[0] == self.tenant
            return Rows(self.events_by_month.get((params[1], params[2]), []))
        if "FROM segments_by_tenant" in query:
            assert params[0] == self.tenant
            return Rows(self.segments)
        raise AssertionError(f"Unexpected query: {query}")


def _event(contact_id, cohort_month, segment_ids=()):
    return SimpleNamespace(
        event_id=uuid4(),
        contact_id=contact_id,
        cohort_month=cohort_month,
        segment_ids=set(segment_ids),
    )


def test_customer_lifecycle_returns_funnel_cohort_retention_and_segment_performance():
    tenant = uuid4()
    current_month = _month_offset(datetime.now(timezone.utc).date(), 0)
    previous_month = _month_offset(current_month, -1)
    segment_id = uuid4()
    contact_a, contact_b, contact_c = uuid4(), uuid4(), uuid4()
    events = {
        (previous_month, "contact_created"): [
            _event(contact_a, previous_month, {segment_id}),
            _event(contact_b, previous_month, {segment_id}),
        ],
        (previous_month, "conversation_started"): [
            _event(contact_a, previous_month, {segment_id}),
        ],
        (current_month, "conversation_started"): [
            _event(contact_a, previous_month, {segment_id}),
            _event(contact_b, previous_month, {segment_id}),
        ],
        (current_month, "deal_created"): [
            _event(contact_a, previous_month, {segment_id}),
        ],
        (current_month, "deal_won"): [
            _event(contact_a, previous_month, {segment_id}),
        ],
        (current_month, "contact_created"): [
            _event(contact_c, current_month, {segment_id}),
        ],
    }
    session = LifecycleAnalyticsSession(
        tenant,
        events,
        [SimpleNamespace(segment_id=segment_id, name="VIP customers")],
    )

    result = customer_lifecycle_analytics(
        _request(session), 2, {"tenant_id": str(tenant)}
    )

    funnel = {item["event_type"]: item for item in result["funnel"]}
    assert funnel["contact_created"]["contacts"] == 3
    assert funnel["conversation_started"]["contacts"] == 2
    assert funnel["deal_created"]["contacts"] == 1
    assert funnel["deal_won"]["contacts"] == 1
    assert funnel["deal_won"]["conversion_from_previous"] == 1.0

    cohorts = {item["cohort_month"]: item for item in result["cohorts"]}
    previous = cohorts[previous_month.isoformat()]
    assert previous["cohort_size"] == 2
    assert previous["activity"][0]["active_contacts"] == 2
    assert previous["activity"][1]["active_contacts"] == 2
    assert previous["activity"][1]["retention_rate"] == 1.0

    segment = result["segments"][0]
    assert segment["segment_id"] == str(segment_id)
    assert segment["name"] == "VIP customers"
    assert segment["contacts"] == 2
    assert segment["conversations"] == 2
    assert segment["deals"] == 1
    assert segment["won_deals"] == 1
    assert all(params[0] == tenant for _query, params in session.calls)


def test_customer_lifecycle_scan_budget_is_enforced_per_request():
    tenant = uuid4()
    current_month = _month_offset(datetime.now(timezone.utc).date(), 0)
    too_many = [_event(uuid4(), current_month) for _ in range(20001)]
    session = LifecycleAnalyticsSession(
        tenant,
        {(current_month, "contact_created"): too_many},
    )

    with pytest.raises(HTTPException) as caught:
        customer_lifecycle_analytics(
            _request(session), 1, {"tenant_id": str(tenant)}
        )

    assert caught.value.status_code == 413
    query, params = session.calls[0]
    assert "LIMIT %s" in query
    assert params == (tenant, current_month, "contact_created", 20001)


def test_customer_lifecycle_month_range_is_validated():
    tenant = uuid4()
    session = LifecycleAnalyticsSession(tenant)
    with pytest.raises(HTTPException) as caught:
        customer_lifecycle_analytics(
            _request(session), 13, {"tenant_id": str(tenant)}
        )
    assert caught.value.status_code == 422


def test_lifecycle_telemetry_snapshots_segment_ids_without_storing_contact_pii():
    class Session:
        def __init__(self, segment_rows):
            self.segment_rows = segment_rows
            self.calls = []

        def execute(self, query, params=None):
            self.calls.append((query, params))
            if "FROM segments_by_tenant" in query:
                return Rows(self.segment_rows)
            return Rows()

    tenant, contact_id, conversation_id = uuid4(), uuid4(), uuid4()
    vip_id, inactive_id = uuid4(), uuid4()
    segments = [
        SimpleNamespace(
            segment_id=vip_id,
            definition_json='{"match":"all","conditions":[{"field":"tags","op":"contains","value":"vip"}]}',
        ),
        SimpleNamespace(
            segment_id=inactive_id,
            definition_json='{"match":"all","conditions":[{"field":"status","op":"eq","value":"inactive"}]}',
        ),
    ]
    session = Session(segments)
    now = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    contact = {
        "status": "active",
        "email": "private@example.com",
        "phone": "+911234567890",
        "tags": {"vip"},
        "created_at": datetime(2026, 10, 2, 10, 0, tzinfo=timezone.utc),
    }

    first = record_customer_lifecycle_event(
        session, tenant, contact_id, "conversation_started", "conversation",
        conversation_id, now, contact,
    )
    second = record_customer_lifecycle_event(
        session, tenant, contact_id, "conversation_started", "conversation",
        conversation_id, now, contact,
    )

    assert first == second
    insert_query, params = session.calls[-1]
    assert "IF NOT EXISTS" in insert_query
    assert params[0] == tenant
    assert params[2] == "conversation_started"
    assert params[5] == contact_id
    assert params[6].isoformat() == "2026-10-01"
    assert params[9] == {vip_id}
    assert "private@example.com" not in str(params)
    assert "+911234567890" not in str(params)


def test_lifecycle_event_without_a_linked_contact_is_ignored():
    class Session:
        def execute(self, *_args, **_kwargs):
            raise AssertionError("must not query for an unlinked contact")

    assert record_customer_lifecycle_event(
        Session(), uuid4(), None, "conversation_started", "conversation",
        uuid4(), datetime.now(timezone.utc),
    ) is None
