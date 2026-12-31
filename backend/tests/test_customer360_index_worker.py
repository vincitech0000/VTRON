from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4
from app.customer360_index_worker import apply_index_event, process_customer360_outbox_once


class FakeSession:
    def __init__(self, rows=None):
        self.rows = rows or []
        self.calls = []
    def execute(self, query, params):
        self.calls.append((str(query), params))
        if "customer360_index_outbox_by_shard WHERE" in str(query):
            return self.rows
        return SimpleNamespace()


def test_customer360_deal_projection_is_idempotent_upsert():
    tenant, contact, deal = uuid4(), uuid4(), uuid4()
    now = datetime.now(timezone.utc)
    event = SimpleNamespace(
        tenant_id=tenant, contact_id=contact, resource_type="deals",
        action="upsert", updated_at=now, resource_id=deal,
        payload_json='{"title":"Renewal","pipeline":"Sales","stage":"Won","value":"100","currency":"INR","status":"open"}',
    )
    session = FakeSession()
    apply_index_event(session, event)
    apply_index_event(session, event)
    inserts = [call for call in session.calls if "INSERT INTO deals_by_contact" in call[0]]
    assert len(inserts) == 2
    assert inserts[0][1] == inserts[1][1]


def test_customer360_delete_projection_targets_exact_version():
    tenant, contact, task = uuid4(), uuid4(), uuid4()
    now = datetime.now(timezone.utc)
    event = SimpleNamespace(
        tenant_id=tenant, contact_id=contact, resource_type="tasks",
        action="delete", updated_at=now, resource_id=task, payload_json="{}",
    )
    session = FakeSession()
    apply_index_event(session, event)
    assert "DELETE FROM tasks_by_contact" in session.calls[0][0]
    assert session.calls[0][1] == (tenant, contact, now, task)


def test_customer360_outbox_removes_only_after_successful_projection():
    tenant, contact, deal, event_id = uuid4(), uuid4(), uuid4(), uuid4()
    now = datetime.now(timezone.utc)
    row = SimpleNamespace(
        shard=tenant.int % 16, created_at=now, event_id=event_id,
        tenant_id=tenant, contact_id=contact, resource_type="deals",
        resource_id=deal, action="upsert", updated_at=now,
        payload_json='{"title":"A"}',
    )
    session = FakeSession([row])
    assert process_customer360_outbox_once(session, row.shard) == 1
    assert "INSERT INTO deals_by_contact" in session.calls[1][0]
    assert "DELETE FROM customer360_index_outbox_by_shard" in session.calls[2][0]


def test_customer360_deal_outbox_decodes_decimal_values():
    from decimal import Decimal
    tenant, contact, deal = uuid4(), uuid4(), uuid4()
    now = datetime.now(timezone.utc)
    event = SimpleNamespace(
        tenant_id=tenant, contact_id=contact, resource_type="deals",
        action="upsert", updated_at=now, resource_id=deal,
        payload_json='{"title":"A","value":"1200.50","currency":"INR"}',
    )
    session = FakeSession()
    apply_index_event(session, event)
    insert = next(call for call in session.calls if "INSERT INTO deals_by_contact" in call[0])
    assert insert[1][7] == Decimal("1200.50")
