import csv
from datetime import datetime, timedelta, timezone
from io import StringIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.campaigns import (
    campaign_delivery_operations,
    export_campaign_delivery_operations_csv,
)


class Rows:
    def __init__(self, rows):
        self.rows = rows

    def __iter__(self):
        return iter(self.rows)

    def one(self):
        return self.rows[0] if self.rows else None


class Session:
    def __init__(self, campaign, dispatches, events, claims, replay_history=None):
        self.campaign = campaign
        self.dispatches = dispatches
        self.events = events
        self.claims = iter(claims)
        self.replay_history = replay_history or {}
        self.calls = []

    def execute(self, query, params=None):
        self.calls.append((query, params))
        if "FROM campaigns_by_tenant" in query:
            return Rows([self.campaign] if self.campaign else [])
        if "FROM campaign_dispatch_by_campaign" in query:
            return Rows(self.dispatches)
        if "FROM campaign_delivery_event_processing_by_dispatch" in query:
            return Rows(self.events.get(params[1], []))
        if "FROM campaign_delivery_event_claims_by_dispatch" in query:
            return Rows([next(self.claims, None)] if self.claims else [])
        if "FROM campaign_delivery_replay_history_by_dispatch" in query:
            return Rows(self.replay_history.get(params[1], []))
        raise AssertionError(f"Unexpected query: {query}")


def _request(session):
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session))
    )


def test_campaign_delivery_operations_returns_stale_callback_and_retry_diagnostics():
    tenant, campaign_id, dispatch_id = uuid4(), uuid4(), uuid4()
    event_time = datetime.now(timezone.utc) - timedelta(minutes=15)
    lease_until = datetime.now(timezone.utc) + timedelta(seconds=30)
    campaign = SimpleNamespace(
        campaign_id=campaign_id, name="Winter launch", channel="email", status="scheduled"
    )
    dispatch = SimpleNamespace(dispatch_id=dispatch_id, status="sent")
    event = SimpleNamespace(
        provider_event_id="svix-event-1",
        event_type="email.delivered",
        occurred_at=event_time - timedelta(days=1),
        received_at=event_time.replace(tzinfo=None),
        processed=False,
        attempts=2,
        last_error="temporary Cassandra timeout",
    )
    claim = SimpleNamespace(
        worker_id="delivery-worker-2",
        lease_until=lease_until.replace(tzinfo=None),
        attempts=3,
    )
    session = Session(campaign, [dispatch], {dispatch_id: [event]}, [claim])

    result = campaign_delivery_operations(
        str(campaign_id), _request(session), {"tenant_id": str(tenant), "role": "owner"}
    )

    assert result["dispatch_count"] == 1
    assert result["callback_event_count"] == 1
    assert result["pending_events"] == 1
    assert result["stale_events"] == 1
    assert result["events_with_errors"] == 1
    assert result["total_processing_attempts"] == 3
    assert result["items"][0]["state"] == "stale"
    assert result["items"][0]["received_at"] == event_time.isoformat()
    assert result["items"][0]["last_error"] == "temporary Cassandra timeout"
    assert result["items"][0]["lease_owner"] == "delivery-worker-2"
    assert result["items"][0]["retry_after"] is None
    assert all(params[0] == tenant for _query, params in session.calls)


def test_campaign_delivery_operations_marks_completed_callbacks():
    tenant, campaign_id, dispatch_id = uuid4(), uuid4(), uuid4()
    campaign = SimpleNamespace(
        campaign_id=campaign_id, name="Completed", channel="email", status="completed"
    )
    dispatch = SimpleNamespace(dispatch_id=dispatch_id, status="delivered")
    event = SimpleNamespace(
        provider_event_id="svix-event-2",
        event_type="email.delivered",
        occurred_at=datetime.now(timezone.utc),
        processed=True,
        attempts=1,
        last_error=None,
    )
    session = Session(campaign, [dispatch], {dispatch_id: [event]}, [None])
    result = campaign_delivery_operations(
        str(campaign_id), _request(session), {"tenant_id": str(tenant), "role": "owner"}
    )
    assert result["processed_events"] == 1
    assert result["pending_events"] == 0
    assert result["stale_events"] == 0
    assert result["items"][0]["state"] == "processed"
    assert result["items"][0]["lease_owner"] is None


def test_campaign_delivery_operations_is_tenant_scoped_and_returns_404():
    tenant = uuid4()
    session = Session(None, [], {}, [])
    with pytest.raises(HTTPException) as caught:
        campaign_delivery_operations(
            str(uuid4()), _request(session), {"tenant_id": str(tenant), "role": "owner"}
        )
    assert caught.value.status_code == 404
    assert session.calls[0][1][0] == tenant
    assert len(session.calls) == 1


def test_campaign_delivery_operations_counts_dead_letter_callbacks():
    tenant, campaign_id, dispatch_id = uuid4(), uuid4(), uuid4()
    campaign = SimpleNamespace(
        campaign_id=campaign_id, name="Needs review", channel="email", status="sending"
    )
    dispatch = SimpleNamespace(dispatch_id=dispatch_id, status="sent")
    event = SimpleNamespace(
        provider_event_id="svix-terminal",
        event_type="email.delivered",
        occurred_at=datetime.now(timezone.utc) - timedelta(hours=1),
        received_at=datetime.now(timezone.utc) - timedelta(hours=1),
        processed=False,
        terminal=True,
        attempts=10,
        last_error="retry limit exhausted",
    )
    session = Session(campaign, [dispatch], {dispatch_id: [event]}, [None])
    result = campaign_delivery_operations(
        str(campaign_id), _request(session), {"tenant_id": str(tenant), "role": "owner"}
    )
    assert result["terminal_events"] == 1
    assert result["pending_events"] == 0
    assert result["stale_events"] == 0
    assert result["items"][0]["state"] == "dead_letter"
    assert result["items"][0]["terminal"] is True


def test_campaign_delivery_operations_paginates_sorted_events_with_total_count():
    tenant, campaign_id, dispatch_id = uuid4(), uuid4(), uuid4()
    campaign = SimpleNamespace(
        campaign_id=campaign_id, name="Paged campaign", channel="email", status="scheduled"
    )
    dispatch = SimpleNamespace(dispatch_id=dispatch_id, status="sent")
    base = datetime.now(timezone.utc)
    events = [
        SimpleNamespace(
            provider_event_id=f"event-{index}",
            event_type="email.delivered",
            occurred_at=base - timedelta(minutes=index),
            received_at=base - timedelta(minutes=index),
            processed=True,
            terminal=False,
            attempts=1,
            last_error=None,
        )
        for index in range(3)
    ]
    session = Session(campaign, [dispatch], {dispatch_id: events}, [None, None, None])
    result = campaign_delivery_operations(
        str(campaign_id),
        _request(session),
        limit=1,
        offset=1,
        user={"tenant_id": str(tenant), "role": "owner"},
    )
    assert result["total_items"] == 3
    assert result["limit"] == 1
    assert result["offset"] == 1
    assert result["has_more"] is True
    assert len(result["items"]) == 1
    assert result["items"][0]["provider_event_id"] == "event-1"


def test_campaign_delivery_operations_filters_state_before_pagination():
    tenant, campaign_id, dispatch_id = uuid4(), uuid4(), uuid4()
    campaign = SimpleNamespace(
        campaign_id=campaign_id, name="Filtered campaign", channel="email", status="scheduled"
    )
    dispatch = SimpleNamespace(dispatch_id=dispatch_id, status="sent")
    now = datetime.now(timezone.utc)
    events = [
        SimpleNamespace(
            provider_event_id="processed-event", event_type="email.delivered",
            occurred_at=now, received_at=now, processed=True, terminal=False,
            attempts=1, last_error=None,
        ),
        SimpleNamespace(
            provider_event_id="pending-event", event_type="email.delayed",
            occurred_at=now - timedelta(minutes=1), received_at=now,
            processed=False, terminal=False, attempts=1, last_error=None,
        ),
    ]
    session = Session(campaign, [dispatch], {dispatch_id: events}, [None, None])
    result = campaign_delivery_operations(
        str(campaign_id), _request(session),
        user={"tenant_id": str(tenant), "role": "owner"},
        state="processed",
    )
    assert result["state_filter"] == "processed"
    assert result["total_items"] == 1
    assert [item["provider_event_id"] for item in result["items"]] == ["processed-event"]


def test_campaign_delivery_operations_rejects_unknown_state_filter():
    tenant, campaign_id = uuid4(), uuid4()
    session = Session(None, [], {}, [])
    with pytest.raises(HTTPException) as caught:
        campaign_delivery_operations(
            str(campaign_id), _request(session),
            user={"tenant_id": str(tenant), "role": "owner"},
            state="unknown",
        )
    assert caught.value.status_code == 422
    assert session.calls == []



def test_campaign_delivery_operations_csv_exports_filtered_tenant_page_and_neutralizes_formulas():
    tenant, campaign_id, dispatch_id = uuid4(), uuid4(), uuid4()
    campaign = SimpleNamespace(
        campaign_id=campaign_id, name="CSV launch", channel="email", status="scheduled"
    )
    dispatch = SimpleNamespace(dispatch_id=dispatch_id, status="sent")
    event = SimpleNamespace(
        provider_event_id="svix-export-1",
        event_type="email.delivered",
        occurred_at=datetime.now(timezone.utc),
        received_at=datetime.now(timezone.utc),
        processed=False,
        terminal=False,
        attempts=2,
        last_error="=HYPERLINK(\"https://bad.example\",\"open\")",
    )
    session = Session(campaign, [dispatch], {dispatch_id: [event]}, [None])

    response = export_campaign_delivery_operations_csv(
        str(campaign_id),
        _request(session),
        user={"tenant_id": str(tenant), "role": "owner"},
        state="pending",
    )

    assert response.status_code == 200
    assert response.media_type == "text/csv; charset=utf-8"
    assert response.headers["X-Exported-Rows"] == "1"
    assert response.headers["X-Total-Matching-Rows"] == "1"
    rows = list(csv.DictReader(StringIO(response.body.decode("utf-8"))))
    assert len(rows) == 1
    assert rows[0]["campaign_id"] == str(campaign_id)
    assert rows[0]["provider_event_id"] == "svix-export-1"
    assert rows[0]["state"] == "pending"
    assert rows[0]["last_error"].startswith("'=")
    assert all(params[0] == tenant for _query, params in session.calls)


def test_campaign_delivery_operations_csv_preserves_offset_and_state_validation():
    tenant, campaign_id, dispatch_id = uuid4(), uuid4(), uuid4()
    campaign = SimpleNamespace(
        campaign_id=campaign_id, name="CSV pages", channel="email", status="scheduled"
    )
    dispatch = SimpleNamespace(dispatch_id=dispatch_id, status="sent")
    now = datetime.now(timezone.utc)
    events = [
        SimpleNamespace(
            provider_event_id=f"csv-{index}",
            event_type="email.delivered",
            occurred_at=now - timedelta(minutes=index),
            received_at=now - timedelta(minutes=index),
            processed=True,
            terminal=False,
            attempts=1,
            last_error=None,
        )
        for index in range(2)
    ]
    session = Session(campaign, [dispatch], {dispatch_id: events}, [None, None])

    response = export_campaign_delivery_operations_csv(
        str(campaign_id),
        _request(session),
        user={"tenant_id": str(tenant), "role": "owner"},
        offset=1,
        limit=1,
        state="processed",
    )
    rows = list(csv.DictReader(StringIO(response.body.decode("utf-8"))))
    assert len(rows) == 1
    assert rows[0]["provider_event_id"] == "csv-1"

    with pytest.raises(HTTPException) as invalid_limit:
        export_campaign_delivery_operations_csv(
            str(campaign_id), _request(session),
            user={"tenant_id": str(tenant), "role": "owner"}, limit=501,
        )
    assert invalid_limit.value.status_code == 422

    with pytest.raises(HTTPException) as caught:
        export_campaign_delivery_operations_csv(
            str(campaign_id),
            _request(session),
            user={"tenant_id": str(tenant), "role": "owner"},
            state="invalid",
        )
    assert caught.value.status_code == 422


def test_campaign_delivery_operations_csv_does_not_disclose_other_tenants_campaign():
    tenant = uuid4()
    session = Session(None, [], {}, [])
    with pytest.raises(HTTPException) as caught:
        export_campaign_delivery_operations_csv(
            str(uuid4()),
            _request(session),
            user={"tenant_id": str(tenant), "role": "owner"},
        )
    assert caught.value.status_code == 404
    assert len(session.calls) == 1


def test_campaign_delivery_operations_stops_when_callback_scan_exceeds_budget():
    tenant, campaign_id, dispatch_id = uuid4(), uuid4(), uuid4()
    campaign = SimpleNamespace(
        campaign_id=campaign_id, name="Large callback campaign", channel="email", status="scheduled"
    )
    dispatch = SimpleNamespace(dispatch_id=dispatch_id, status="sent")
    event = SimpleNamespace(
        provider_event_id="large-event",
        event_type="email.delivered",
        occurred_at=datetime.now(timezone.utc),
        received_at=datetime.now(timezone.utc),
        processed=True,
        terminal=False,
        attempts=1,
        last_error=None,
    )
    session = Session(campaign, [dispatch], {dispatch_id: [event] * 10001}, [])
    with pytest.raises(HTTPException) as caught:
        campaign_delivery_operations(
            str(campaign_id), _request(session),
            user={"tenant_id": str(tenant), "role": "owner"},
        )
    assert caught.value.status_code == 413
    event_query = next(query for query, _params in session.calls if "campaign_delivery_event_processing_by_dispatch" in query)
    assert "LIMIT %s" in event_query


def test_campaign_delivery_operations_stops_when_replay_history_scan_exceeds_budget():
    tenant, campaign_id = uuid4(), uuid4()
    campaign = SimpleNamespace(
        campaign_id=campaign_id, name="Large replay history", channel="email", status="scheduled"
    )
    dispatches = [SimpleNamespace(dispatch_id=uuid4(), status="sent") for _ in range(101)]
    replay_history = {
        dispatch.dispatch_id: [
            SimpleNamespace(
                replay_id=uuid4(), provider_event_id=f"event-{index}",
                requested_by=uuid4(), reason=None,
                requested_at=datetime.now(timezone.utc), status="completed",
                completed_at=datetime.now(timezone.utc), outcome="processed",
                last_error=None,
            )
            for index in range(100)
        ]
        for dispatch in dispatches
    }
    session = Session(campaign, dispatches, {}, [], replay_history=replay_history)
    with pytest.raises(HTTPException) as caught:
        campaign_delivery_operations(
            str(campaign_id), _request(session),
            user={"tenant_id": str(tenant), "role": "owner"},
        )
    assert caught.value.status_code == 413
    replay_query = next(query for query, _params in session.calls if "campaign_delivery_replay_history_by_dispatch" in query)
    assert "LIMIT %s" in replay_query
