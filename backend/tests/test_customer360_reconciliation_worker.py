from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

from app.customer360_reconciliation_worker import (
    _project_deal, _project_task, reconcile_tenant_resource_page,
)


class FakePageResult:
    def __init__(self, rows, paging_state=None):
        self.current_rows = rows
        self.paging_state = paging_state


class FakeSession:
    def __init__(self, rows=None, paging_state=None):
        self.rows = rows or []
        self.next_state = paging_state
        self.calls = []
    def execute(self, query, params, **kwargs):
        self.calls.append((str(query),params,kwargs))
        if "customer360_reconciliation_state_by_tenant" in str(query) and "SELECT" in str(query):
            return SimpleNamespace(paging_state=None)
        if "FROM deals_by_tenant" in str(query) or "FROM tasks_by_tenant" in str(query):
            return FakePageResult(self.rows,self.next_state)
        return SimpleNamespace()


def test_deal_reconciliation_projects_contact_linked_canonical_row():
    tenant,contact,deal=uuid4(),uuid4(),uuid4()
    now=datetime.now(timezone.utc)
    session=FakeSession()
    row=SimpleNamespace(contact_id=contact,updated_at=now,deal_id=deal,title="Renewal",
                        pipeline="Sales",stage="Won",value=100,currency="INR",status="open")
    assert _project_deal(session,tenant,row) is True
    assert "INSERT INTO deals_by_contact" in session.calls[0][0]
    assert session.calls[0][1][1] == contact


def test_task_reconciliation_skips_unlinked_records():
    tenant=uuid4()
    session=FakeSession()
    row=SimpleNamespace(contact_id=None)
    assert _project_task(session,tenant,row) is False
    assert session.calls == []


def test_reconciliation_persists_paging_state_for_next_bounded_page():
    tenant,contact,deal=uuid4(),uuid4(),uuid4()
    now=datetime.now(timezone.utc)
    row=SimpleNamespace(contact_id=contact,updated_at=now,deal_id=deal,title="Test",
                        pipeline=None,stage=None,value=None,currency="INR",status="open")
    session=FakeSession([row],b"next-page-state")
    result=reconcile_tenant_resource_page(session,tenant,"deals",now)
    assert result["has_more"] is True
    assert result["projections_repaired"] == 1
    assert any("INSERT INTO customer360_reconciliation_state_by_tenant" in q for q,_,_ in session.calls)
