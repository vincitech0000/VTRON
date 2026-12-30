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
