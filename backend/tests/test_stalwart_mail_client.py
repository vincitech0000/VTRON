import base64, json
from types import SimpleNamespace
from uuid import uuid4
from urllib.error import HTTPError
import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException, Response
from app.stalwart_mail_client import (JmapClient, MailAuthError, MailError, MAIL, MAIL_COOKIE,
    login_mailbox, _seal, context, _issue_event_ticket, _verify_event_ticket)


class HttpResponse:
    def __init__(self,payload): self.payload=payload
    def __enter__(self): return self
    def __exit__(self,*args): return False
    def read(self,size): return self.payload


class Session:
    def __init__(self,tenant,mid,email,account,status="active"):
        self.tenant,self.mid,self.email,self.account,self.status=tenant,mid,email,account,status
        self.calls=[]
    def execute(self,q,p):
        self.calls.append((q,p))
        if "mailbox_claims_by_email" in q:
            row=SimpleNamespace(tenant_id=self.tenant,mailbox_id=self.mid,status=self.status) if p[0]==self.email else None
        elif "mailboxes_by_tenant" in q:
            row=SimpleNamespace(email=self.email,domain_name=self.email.split("@")[1],
                stalwart_account_id=self.account,status=self.status) if p==(self.tenant,self.mid) else None
        else: raise AssertionError(q)
        return SimpleNamespace(one=lambda:row)


class FakeClient:
    def __init__(self,email,password,account="stalwart-acc"):
        self.email,self.password,self.account_id=email,password,account
    def authenticate(self): return {"primaryAccounts":{MAIL:self.account_id}}


def make_req(session,factory=None,cookie=None):
    state=SimpleNamespace(cassandra_session=session)
    if factory: state.stalwart_mail_factory=factory
    return SimpleNamespace(app=SimpleNamespace(state=state),cookies={MAIL_COOKIE:cookie} if cookie else {})


def user(tenant): return {"tenant_id":str(tenant),"user_id":str(uuid4()),"role":"owner"}


def test_jmap_client_uses_basic_auth_and_primary_mail_account():
    seen={}
    def opener(req,timeout):
        seen["auth"]=req.get_header("Authorization")
        return HttpResponse(json.dumps({"primaryAccounts":{MAIL:"acc1"},"accounts":{"acc1":{}}}).encode())
    c=JmapClient("https://mail.example.test","box@example.test","mail-password",opener=opener)
    c.authenticate()
    assert seen["auth"]=="Basic "+base64.b64encode(b"box@example.test:mail-password").decode()
    assert c.account_id=="acc1"


def test_jmap_client_requires_https_and_maps_401():
    with pytest.raises(MailError,match="HTTPS"): JmapClient("http://mail.example.test","a@b.test","pw")
    def bad(*a,**k): raise HTTPError("https://mail.example.test/jmap/session",401,"no",{},None)
    with pytest.raises(MailAuthError): JmapClient("https://mail.example.test","a@b.test","pw",opener=bad).authenticate()


def test_jmap_mail_session_login_sets_encrypted_httponly_cookie(monkeypatch):
    tenant,mid=uuid4(),uuid4(); email="owner@example.test"
    s=Session(tenant,mid,email,"stalwart-acc"); fake=FakeClient(email,"never-store-this-password")
    monkeypatch.setenv("VYTRON_MAIL_SESSION_KEY",Fernet.generate_key().decode())
    monkeypatch.setenv("VYTRON_MAIL_COOKIE_SECURE","false")
    response=Response()
    result=login_mailbox({"email":email,"password":"never-store-this-password"},
        make_req(s,lambda *_:fake),response,user(tenant))
    cookie=response.headers["set-cookie"]
    assert result["status"]=="connected" and "httponly" in cookie.lower()
    assert "samesite=strict" in cookie.lower()
    assert "never-store-this-password" not in cookie


def test_mail_session_is_bound_to_vytron_user_and_active_mailbox(monkeypatch):
    tenant,mid=uuid4(),uuid4(); email="owner@example.test"; u=user(tenant)
    s=Session(tenant,mid,email,"stalwart-acc")
    monkeypatch.setenv("VYTRON_MAIL_SESSION_KEY",Fernet.generate_key().decode())
    token=_seal({"tenant_id":str(tenant),"user_id":str(u["user_id"]),"email":email,
                 "password":"secret","account_id":"stalwart-acc"})
    assert context(make_req(s,lambda *_:FakeClient(email,"secret"),token),u)[1]==email
    other=user(tenant)
    with pytest.raises(HTTPException) as exc: context(make_req(s,None,token),other)
    assert exc.value.status_code==403
    inactive=Session(tenant,mid,email,"stalwart-acc","disabled")
    with pytest.raises(HTTPException): context(make_req(inactive,lambda *_:FakeClient(email,"secret"),token),u)


def test_mail_session_rejects_expired_or_invalid_cookie(monkeypatch):
    tenant,mid=uuid4(),uuid4(); email="owner@example.test"; u=user(tenant)
    s=Session(tenant,mid,email,"stalwart-acc")
    monkeypatch.setenv("VYTRON_MAIL_SESSION_KEY",Fernet.generate_key().decode())
    with pytest.raises(HTTPException) as exc: context(make_req(s,None,"bad-cookie"),u)
    assert exc.value.status_code==401


def test_send_message_imports_into_drafts_before_submission():
    class FakeSend(JmapClient):
        def __init__(self):
            self.base_url="https://mail.example.test"
            self.email="owner@example.test"; self.account_id="acc"; self.calls=[]; self.upload=None
        def call(self,method,args,submission=False):
            self.calls.append((method,args,submission))
            if method=="Identity/get": return {"list":[{"id":"identity","email":self.email}]}
            if method=="Email/import":
                assert args["emails"]["newDraft"]["mailboxIds"]=={"drafts":True}
                return {"created":{"newDraft":{"id":"draft"}}}
            if method=="EmailSubmission/set": return {"created":{"newSubmission":{"id":"submission"}}}
            raise AssertionError(method)
        def folders(self): return [{"id":"drafts","role":"drafts"},{"id":"sent","role":"sent"}]
        def request(self,*args,**kwargs): return b'{"blobId":"blob-1"}'
    client=FakeSend()
    result=client.send(["to@example.test"],[],[],"Subject","Body",[])
    assert result["status"]=="queued"
    assert client.calls[-1][0]=="EmailSubmission/set" and client.calls[-1][2] is True


def test_mail_event_ticket_is_signed_and_expires(monkeypatch):
    monkeypatch.setenv("VYTRON_TOKEN_SECRET","t"*48)
    ticket=_issue_event_ticket("tenant-1","user-1","box@example.test","account-1")
    payload=_verify_event_ticket(ticket)
    assert payload["tenant_id"]=="tenant-1"
    assert payload["account_id"]=="account-1"
    raw,signature=ticket.split(".",1)
    with pytest.raises(HTTPException):
        _verify_event_ticket(raw+"x."+signature)
    monkeypatch.setattr("app.stalwart_mail_client.time.time", lambda: 4_000_000_000)
    with pytest.raises(HTTPException) as exc:
        _verify_event_ticket(ticket)
    assert exc.value.status_code == 401


def test_mail_event_ticket_requires_server_signing_secret(monkeypatch):
    monkeypatch.delenv("VYTRON_TOKEN_SECRET",raising=False)
    with pytest.raises(HTTPException) as exc:
        _issue_event_ticket("tenant-1","user-1","box@example.test","account-1")
    assert exc.value.status_code==503


def test_jmap_event_stream_uses_advertised_same_origin_url_and_basic_auth():
    captured={}
    class StreamResponse:
        def __init__(self):
            self.lines=iter([b"event: StateChange\n",b'data: {"changed":{}}\n',b"\n",b""])
            self.closed=False
        def readline(self,limit): return next(self.lines)
        def close(self): self.closed=True
    stream=StreamResponse()
    def opener(request,timeout):
        if request.full_url.endswith("/jmap/session"):
            return HttpResponse(json.dumps({
                "primaryAccounts":{MAIL:"acc1"},"accounts":{"acc1":{}},
                "eventSourceUrl":"https://mail.example.test/jmap/eventsource/?types={types}&closeafter={closeafter}&ping={ping}",
            }).encode())
        captured["url"]=request.full_url
        captured["authorization"]=request.get_header("Authorization")
        captured["timeout"]=timeout
        return stream
    client=JmapClient("https://mail.example.test","box@example.test","secret",opener=opener)
    rows=list(client.event_stream())
    assert rows==[b"event: StateChange\n",b'data: {"changed":{}}\n',b"\n"]
    assert "types=Email,Mailbox" in captured["url"]
    assert "closeafter=state" in captured["url"]
    assert "ping=45" in captured["url"]
    assert captured["authorization"].startswith("Basic ")
    assert captured["timeout"]==75
    assert stream.closed is True


def test_jmap_event_stream_rejects_advertised_cross_origin_url():
    calls=[]
    def opener(request,timeout):
        calls.append(request.full_url)
        return HttpResponse(json.dumps({
            "primaryAccounts":{MAIL:"acc1"},"accounts":{"acc1":{}},
            "eventSourceUrl":"https://attacker.example/jmap/eventsource/?types={types}&closeafter={closeafter}&ping={ping}",
        }).encode())
    client=JmapClient("https://mail.example.test","box@example.test","secret",opener=opener)
    events=list(client.event_stream())
    assert events == [b"event: sync-error\\ndata: {}\\n\\n"]
    # Only the authenticated JMAP session request is made; no credentials go to attacker.example.
    assert calls == ["https://mail.example.test/jmap/session"]



def test_event_ticket_endpoint_requires_active_tenant_mailbox_and_returns_short_lived_ticket(monkeypatch):
    from app.stalwart_mail_client import create_mail_events_ticket
    tenant,mid=uuid4(),uuid4(); email="owner@example.test"; u=user(tenant)
    s=Session(tenant,mid,email,"stalwart-acc")
    fake=FakeClient(email,"secret")
    monkeypatch.setenv("VYTRON_MAIL_SESSION_KEY",Fernet.generate_key().decode())
    monkeypatch.setenv("VYTRON_TOKEN_SECRET","x"*48)
    cookie=_seal({"tenant_id":str(tenant),"user_id":u["user_id"],"email":email,
                  "password":"secret","account_id":"stalwart-acc"})
    result=create_mail_events_ticket(make_req(s,lambda *_:fake,cookie),u)
    claims=_verify_event_ticket(result["ticket"])
    assert result["expires_in"]==20*60
    assert claims["tenant_id"]==str(tenant)
    assert claims["account_id"]=="stalwart-acc"
