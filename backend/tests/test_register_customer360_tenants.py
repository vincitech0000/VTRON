import pytest
from uuid import uuid4
from types import SimpleNamespace

from app.register_customer360_tenants import parse_tenant_ids, register_tenants


def test_parse_explicit_legacy_tenant_ids():
    first,second=uuid4(),uuid4()
    assert parse_tenant_ids(f"{first},{second}") == [first,second]


def test_reject_empty_and_duplicate_tenant_registration_input():
    with pytest.raises(ValueError,match="explicit tenant UUIDs"):
        parse_tenant_ids("")
    value=str(uuid4())
    with pytest.raises(ValueError,match="duplicates"):
        parse_tenant_ids(value+","+value)


class FakeResult:
    def __init__(self,row=None): self.row=row
    def one(self): return self.row


class FakeSession:
    def __init__(self,tenant): self.tenant=tenant; self.calls=[]
    def execute(self,query,params):
        self.calls.append((str(query),params))
        if "FROM tenants_by_id" in str(query):
            return FakeResult(SimpleNamespace(created_at=None) if params[0]==self.tenant else None)
        return FakeResult()


def test_register_existing_tenant_uses_deterministic_shard_and_checks_existence():
    tenant=uuid4()
    session=FakeSession(tenant)
    assert register_tenants(session,[tenant]) == 1
    insert=session.calls[1]
    assert "INSERT INTO tenant_registry_by_shard" in insert[0]
    assert insert[1][0] == tenant.int % 16
    with pytest.raises(ValueError,match="Tenant does not exist"):
        register_tenants(session,[uuid4()])
