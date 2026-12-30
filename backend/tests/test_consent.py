from types import SimpleNamespace
from uuid import uuid4
import pytest
from fastapi import HTTPException
from app.consent import set_contact_consent, ConsentInput

class Session:
    def __init__(self,exists=True): self.exists=exists;self.calls=[]
    def execute(self,q,p):
        self.calls.append((q,p))
        return SimpleNamespace(one=lambda:SimpleNamespace(contact_id=p[1]) if self.exists and "contacts_by_tenant" in q else None)

def test_consent_write_is_tenant_and_contact_scoped():
    tid,cid=uuid4(),uuid4()
    s=Session()
    req=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=s)))
    result=set_contact_consent(str(cid),ConsentInput(channel="email",status="granted"),req,{"tenant_id":str(tid)})
    assert result["status"]=="granted"
    assert s.calls[-1][1][0]==tid and s.calls[-1][1][1]==cid

def test_consent_rejects_contact_outside_tenant():
    req=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=Session(False))))
    with pytest.raises(HTTPException) as exc:
        set_contact_consent(str(uuid4()),ConsentInput(channel="whatsapp",status="granted"),req,{"tenant_id":str(uuid4())})
    assert exc.value.status_code==404
