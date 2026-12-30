from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4
import pytest
from fastapi import HTTPException
from app.notifications import mark_notification_read

class Session:
    def __init__(self,row=None): self.row=row;self.calls=[]
    def execute(self,q,p):
        self.calls.append((q,p))
        return SimpleNamespace(one=lambda:self.row)

def test_mark_read_is_scoped_to_current_user():
    tid,uid,nid=uuid4(),uuid4(),uuid4()
    created=datetime(2026,12,30)
    s=Session(SimpleNamespace(created_at=created))
    req=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=s)))
    result=mark_notification_read(str(nid),req,{"tenant_id":str(tid),"user_id":str(uid)})
    assert result["notification_id"]==str(nid)
    assert s.calls[0][1][0]==tid and s.calls[0][1][1]==uid
    assert s.calls[1][1][1]==tid and s.calls[1][1][2]==uid
    assert s.calls[2][1][1]==tid and s.calls[2][1][2]==uid

def test_mark_read_hides_other_users_notification():
    s=Session()
    req=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=s)))
    with pytest.raises(HTTPException) as exc:
        mark_notification_read(str(uuid4()),req,{"tenant_id":str(uuid4()),"user_id":str(uuid4())})
    assert exc.value.status_code==404
