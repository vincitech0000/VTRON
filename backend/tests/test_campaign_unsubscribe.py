import asyncio
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app.campaign_unsubscribe import (
    create_unsubscribe_page_url,
    create_unsubscribe_token,
    one_click_campaign_unsubscribe,
    verify_campaign_unsubscribe,
    verify_unsubscribe_token,
)


def _request(token, session, body=b"List-Unsubscribe=One-Click", content_type="application/x-www-form-urlencoded"):
    scope={
        "type":"http",
        "method":"POST",
        "path":"/v1/campaign-unsubscribe",
        "query_string":("token="+token).encode(),
        "headers":[(b"content-type",content_type.encode())],
        "app":SimpleNamespace(state=SimpleNamespace(cassandra_session=session)),
    }
    async def receive():
        return {"type":"http.request","body":body,"more_body":False}
    return Request(scope,receive)


def test_unsubscribe_token_is_signed_and_contains_only_tenant_contact_ids(monkeypatch):
    monkeypatch.setenv("VYTRON_UNSUBSCRIBE_SECRET","x"*48)
    tenant_id,contact_id=uuid4(),uuid4()
    token=create_unsubscribe_token(tenant_id,contact_id)
    assert verify_unsubscribe_token(token)==(tenant_id,contact_id)
    encoded=token.split(".",1)[0]
    import base64,json
    payload=json.loads(base64.urlsafe_b64decode(encoded+"="*(-len(encoded)%4)))
    assert payload=={"v":1,"tenant_id":str(tenant_id),"contact_id":str(contact_id),"channel":"email"}
    altered=token.split(".",1)
    signature=altered[1]
    altered[1]=("A" if signature[0]!="A" else "B")+signature[1:]
    with pytest.raises(ValueError):
        verify_unsubscribe_token(".".join(altered))


def test_unsubscribe_url_requires_https_in_production(monkeypatch):
    monkeypatch.setenv("VYTRON_UNSUBSCRIBE_SECRET","x"*48)
    monkeypatch.setenv("VYTRON_ENVIRONMENT","production")
    monkeypatch.setenv("VYTRON_PUBLIC_BASE_URL","http://vytron.example.test")
    with pytest.raises(HTTPException) as exc:
        create_unsubscribe_page_url(uuid4(),uuid4())
    assert exc.value.status_code==503


def test_unsubscribe_verification_is_read_only(monkeypatch):
    monkeypatch.setenv("VYTRON_UNSUBSCRIBE_SECRET","x"*48)
    tenant_id,contact_id=uuid4(),uuid4()
    token=create_unsubscribe_token(tenant_id,contact_id)
    result=verify_campaign_unsubscribe(token)
    assert result=={"valid":True,"channel":"email","action":"confirm_unsubscribe"}


def test_one_click_unsubscribe_withdraws_tenant_scoped_email_consent(monkeypatch):
    monkeypatch.setenv("VYTRON_UNSUBSCRIBE_SECRET","x"*48)
    tenant_id,contact_id=uuid4(),uuid4()
    token=create_unsubscribe_token(tenant_id,contact_id)
    class Session:
        def __init__(self):self.calls=[]
        def execute(self,query,params):
            self.calls.append((query,params))
            if "FROM contacts_by_tenant" in query:
                return SimpleNamespace(one=lambda:SimpleNamespace(contact_id=contact_id))
            if "FROM contact_channel_consent_by_contact" in query:
                return SimpleNamespace(one=lambda:SimpleNamespace(consent_status="granted"))
            return None
    session=Session()
    request=_request(token,session)
    result=asyncio.run(one_click_campaign_unsubscribe(request,token))
    update=next(call for call in session.calls if "UPDATE contact_channel_consent_by_contact" in call[0])
    assert result.status_code==200
    assert update[1][0:2]==("withdrawn","campaign_one_click_unsubscribe")
    assert update[1][4:7]==(tenant_id,contact_id,"email")
    assert "IF consent_status=%s" in update[0]


def test_one_click_unsubscribe_creates_withdrawal_when_consent_row_missing(monkeypatch):
    monkeypatch.setenv("VYTRON_UNSUBSCRIBE_SECRET","x"*48)
    tenant_id,contact_id=uuid4(),uuid4()
    token=create_unsubscribe_token(tenant_id,contact_id)
    class Session:
        def __init__(self):self.calls=[]
        def execute(self,query,params):
            self.calls.append((query,params))
            if "FROM contacts_by_tenant" in query:
                return SimpleNamespace(one=lambda:SimpleNamespace(contact_id=contact_id))
            if "FROM contact_channel_consent_by_contact" in query:
                return SimpleNamespace(one=lambda:None)
            return None
    session=Session()
    response=asyncio.run(one_click_campaign_unsubscribe(_request(token,session),token))
    insert=next(call for call in session.calls if "INSERT INTO contact_channel_consent_by_contact" in call[0])
    assert response.status_code==200
    assert insert[1][0:5]==(tenant_id,contact_id,"email","withdrawn","campaign_one_click_unsubscribe")
    assert "IF NOT EXISTS" in insert[0]


def test_one_click_unsubscribe_rejects_invalid_post_body_without_mutation(monkeypatch):
    monkeypatch.setenv("VYTRON_UNSUBSCRIBE_SECRET","x"*48)
    tenant_id,contact_id=uuid4(),uuid4()
    token=create_unsubscribe_token(tenant_id,contact_id)
    class Session:
        def execute(self,*args,**kwargs):
            pytest.fail("invalid one-click body must be rejected before database access")
    request=_request(token,Session(),body=b"action=unsubscribe")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(one_click_campaign_unsubscribe(request,token))
    assert exc.value.status_code==400


def test_unsubscribe_token_requires_server_key(monkeypatch):
    monkeypatch.delenv("VYTRON_UNSUBSCRIBE_SECRET",raising=False)
    with pytest.raises(HTTPException) as exc:
        create_unsubscribe_token(uuid4(),uuid4())
    assert exc.value.status_code==503
