from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from app.customer360 import customer_360

class FakeResult:
    def __init__(self, rows): self.rows = rows; self.current_rows = rows; self.paging_state = None
    def one(self): return self.rows[0] if self.rows else None
    def __iter__(self): return iter(self.rows)

class FakeSession:
    def __init__(self, contact=True): self.contact=contact; self.calls=[]
    def execute(self, query, params, **kwargs):
        self.calls.append((query, params))
        if "contacts_by_tenant" in str(query):
            return FakeResult([SimpleNamespace(_fields=("contact_id","full_name"), contact_id=params[1], full_name="Test") ] if self.contact else [])
        return FakeResult([])

def test_customer_360_is_tenant_scoped_and_returns_all_sections():
    tenant_id, user_id, contact_id = uuid4(), uuid4(), uuid4()
    session=FakeSession()
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))
    result=customer_360(str(contact_id), request, 25, user={"tenant_id":str(tenant_id),"user_id":str(user_id)})
    assert result["contact"]["full_name"] == "Test"
    assert result["deals"] == result["tasks"] == result["conversations"] == result["activity"] == []
    assert all(call[1][0] == tenant_id for call in session.calls)

def test_customer_360_rejects_invalid_id():
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=FakeSession())))
    with pytest.raises(HTTPException) as exc:
        customer_360("bad-id", request, 50, user={"tenant_id":str(uuid4())})
    assert exc.value.status_code == 400

def test_customer_360_hides_contacts_from_other_tenants():
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=FakeSession(contact=False))))
    with pytest.raises(HTTPException) as exc:
        customer_360(str(uuid4()), request, 50, user={"tenant_id":str(uuid4())})
    assert exc.value.status_code == 404


from app.customer360 import BulkAssociationInput, bulk_associate_customer_records


class BulkFakeSession:
    def __init__(self, rows=None, contact_exists=True):
        self.rows = rows or {}
        self.contact_exists = contact_exists
        self.calls = []
        self.batches = []

    def execute(self, query, params=None, **kwargs):
        if not isinstance(query, str):
            self.batches.append(query)
            return FakeResult([])
        self.calls.append((query, params))
        if "FROM contacts_by_tenant" in query:
            return FakeResult([SimpleNamespace(contact_id=params[1])] if self.contact_exists else [])
        if "FROM deals_by_tenant" in query or "FROM tasks_by_tenant" in query:
            return FakeResult([self.rows[params[1]]] if params[1] in self.rows else [])
        return FakeResult([])


def _bulk_request(session):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))


def test_bulk_customer360_association_updates_canonical_and_outbox_in_one_batch():
    tenant, actor, deal, old_contact, new_contact = (uuid4() for _ in range(5))
    updated_at = datetime.now(timezone.utc)
    row = SimpleNamespace(
        _fields=("deal_id", "contact_id", "updated_at", "title", "pipeline", "stage", "value", "currency", "status"),
        deal_id=deal, contact_id=old_contact, updated_at=updated_at,
        title="Renewal", pipeline="Sales", stage="Proposal", value=Decimal("125.50"),
        currency="INR", status="open",
    )
    session = BulkFakeSession({deal: row})
    body = BulkAssociationInput(resource_type="deals", resource_ids=[deal], contact_id=new_contact)
    result = bulk_associate_customer_records(
        body, _bulk_request(session),
        user={"tenant_id": str(tenant), "user_id": str(actor)},
    )
    assert result["updated"] == 1
    assert result["unchanged"] == 0
    assert result["updated_ids"] == [str(deal)]
    assert len(session.batches) == 1
    batch_statements = session.batches[0]._statements_and_parameters
    assert len(batch_statements) == 3  # canonical update + old-contact delete + new-contact upsert
    assert any("UPDATE deals_by_tenant" in str(statement) for statement, _ in batch_statements)
    assert any("customer360_index_outbox_by_shard" in str(statement) for statement, _ in batch_statements)
    assert any("DELETE FROM deals_by_contact" in query for query, _ in session.calls)
    assert any("INSERT INTO deals_by_contact" in query for query, _ in session.calls)


def test_bulk_customer360_association_rejects_unknown_contact_before_mutations():
    tenant, actor, deal, target = (uuid4() for _ in range(4))
    row = SimpleNamespace(_fields=("deal_id", "contact_id", "updated_at", "title"),
                          deal_id=deal, contact_id=None, updated_at=datetime.now(timezone.utc),
                          title="Renewal")
    session = BulkFakeSession({deal: row}, contact_exists=False)
    body = BulkAssociationInput(resource_type="deals", resource_ids=[deal], contact_id=target)
    with pytest.raises(HTTPException) as exc:
        bulk_associate_customer_records(
            body, _bulk_request(session),
            user={"tenant_id": str(tenant), "user_id": str(actor)},
        )
    assert exc.value.status_code == 404
    assert session.batches == []


def test_bulk_customer360_association_prevalidates_every_resource():
    tenant, actor, deal, missing, target = (uuid4() for _ in range(5))
    row = SimpleNamespace(_fields=("deal_id", "contact_id", "updated_at", "title"),
                          deal_id=deal, contact_id=None, updated_at=datetime.now(timezone.utc),
                          title="Renewal")
    session = BulkFakeSession({deal: row})
    body = BulkAssociationInput(resource_type="deals", resource_ids=[deal, missing], contact_id=target)
    with pytest.raises(HTTPException) as exc:
        bulk_associate_customer_records(
            body, _bulk_request(session),
            user={"tenant_id": str(tenant), "user_id": str(actor)},
        )
    assert exc.value.status_code == 404
    assert session.batches == []
