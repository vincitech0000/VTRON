from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.campaign_provider_reconciliation import list_dispatch_attempts


class Session:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def execute(self, query, params):
        self.calls.append((query, params))
        return self.rows


def test_attempt_listing_is_tenant_and_dispatch_scoped_and_redacts_idempotency_key():
    tenant, dispatch = uuid4(), uuid4()
    row = SimpleNamespace(
        attempt_number=2, provider="meta", state="unknown",
        started_at=datetime(2027, 1, 1, tzinfo=timezone.utc),
        finished_at=None, provider_message_id=None, error_code="TimeoutError",
        idempotency_key="must-not-leak",
    )
    session = Session([row])
    result = list_dispatch_attempts(session, tenant, dispatch, 25)
    query, params = session.calls[0]
    assert "WHERE tenant_id=%s AND dispatch_id=%s LIMIT %s" in query
    assert params == (tenant, dispatch, 25)
    assert result["items"][0]["started_at"] == "2027-01-01T00:00:00+00:00"
    assert "idempotency_key" not in result["items"][0]


@pytest.mark.parametrize("limit", [0, 201])
def test_attempt_listing_rejects_unbounded_limits(limit):
    with pytest.raises(ValueError):
        list_dispatch_attempts(Session([]), uuid4(), uuid4(), limit)
