import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4
import pytest
from fastapi import HTTPException
from app.campaigns import schedule_campaign, preview_campaign

class Result:
    def __init__(self, row=None): self.row=row
    def one(self): return self.row

class Session:
    def __init__(self, rows): self.rows=iter(rows); self.calls=[]
    def execute(self, query, params):
        self.calls.append((query,params))
        return Result(next(self.rows,None))

def test_schedule_requires_future_timezone_aware_time():
    tid,cid=uuid4(),uuid4()
    session=Session([SimpleNamespace(status="draft")])
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))
    result=schedule_campaign(str(cid),SimpleNamespace(scheduled_at=datetime.now(timezone.utc)+timedelta(hours=1)),request,{"tenant_id":str(tid),"user_id":str(uuid4())})
    assert result["status"]=="scheduled"
    assert any("UPDATE campaigns_by_tenant" in query and params[0]=="scheduled" for query,params in session.calls)

def test_schedule_rejects_naive_time():
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=Session([]))))
    with pytest.raises(HTTPException) as exc:
        schedule_campaign(str(uuid4()),SimpleNamespace(scheduled_at=datetime.now()),request,{"tenant_id":str(uuid4())})
    assert exc.value.status_code==422

def test_preview_is_tenant_scoped_and_never_dispatches():
    tid,cid,contact_id=uuid4(),uuid4(),uuid4()
    session=Session([
        SimpleNamespace(channel="email",audience_json=json.dumps({"contact_ids":[str(contact_id)]}),content_json="{}",status="draft"),
        SimpleNamespace(contact_id=contact_id,full_name="A",email="a@example.com",phone=None),
        SimpleNamespace(consent_status="granted"),
    ])
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))
    result=preview_campaign(str(cid),request,{"tenant_id":str(tid)})
    assert result["recipient_count"]==1
    assert result["ineligible_count"]==0
    assert result["dispatch_ready"] is False
    assert all(call[1][0]==tid for call in session.calls)
