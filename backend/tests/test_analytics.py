from datetime import date
from types import SimpleNamespace
from uuid import uuid4
from app.analytics import analytics_overview

class FakeSession:
    def __init__(self): self.calls=[]
    def execute(self,query,params):
        self.calls.append(params)
        return SimpleNamespace(one=lambda:SimpleNamespace(total=2))

def test_analytics_is_tenant_scoped_and_returns_requested_days():
    tenant=uuid4()
    session=FakeSession()
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))
    result=analytics_overview(request,2,{"tenant_id":str(tenant)})
    assert len(result["series"])==2
    assert result["totals"]["contacts_created"]==4
    assert all(call[0]==tenant for call in session.calls)
