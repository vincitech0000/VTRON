import json
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

from app.email_inbox_sync import (
    JmapReadClient, MailSyncError, import_jmap_email, sync_mailbox_once,
)


class Lwt:
    def __init__(self, applied): self.applied = applied


class FakeSession:
    def __init__(self, tenant, mailbox):
        self.tenant, self.mailbox = tenant, mailbox
        self.threads = {}
        self.emails = {}
        self.messages = {}
        self.conversations = {}
        self.tenant_index = {}
        self.status_index = {}
        self.queries = []
        self.credentials = SimpleNamespace(email_state=None, enabled=True)

    def execute(self, query, params):
        self.queries.append((query, params))
        if query.startswith("SELECT email_state,enabled FROM mailbox_sync_credentials"):
            return SimpleNamespace(one=lambda: self.credentials)
        if query.startswith("UPDATE mailbox_sync_credentials"):
            self.credentials.email_state = params[0]
            return None
        if query.startswith("SELECT conversation_id,inbox_bucket,subject,external_contact_id,created_at FROM mail_thread"):
            row = self.threads.get((params[0],params[1],params[2]))
            return SimpleNamespace(one=lambda: row)
        if query.startswith("INSERT INTO mail_thread_conversations") and "IF NOT EXISTS" in query:
            key = (params[0],params[1],params[2])
            if key in self.threads: return Lwt(False)
            self.threads[key] = SimpleNamespace(
                conversation_id=params[3], inbox_bucket=params[4], subject=params[5],
                external_contact_id=params[6], created_at=params[7], updated_at=params[8],
            )
            return Lwt(True)
        if query.startswith("SELECT conversation_id FROM conversations_by_id"):
            row = self.conversations.get((params[0],params[1]))
            return SimpleNamespace(one=lambda: SimpleNamespace(conversation_id=row["conversation_id"]) if row else None)
        if query.startswith("INSERT INTO conversations_by_id"):
            row = {
                "tenant_id":params[0],"conversation_id":params[1],"inbox_bucket":params[2],
                "updated_at":params[3],"channel":params[4],"status":params[5],
                "priority":params[6],"contact_id":params[7],"external_contact_id":params[8],
                "subject":params[9],"last_message_preview":params[10],"assignee_id":params[11],
                "created_at":params[12],
            }
            self.conversations[(params[0],params[1])] = row
            return None
        if query.startswith("INSERT INTO conversations_by_tenant"):
            self.tenant_index[(params[0],params[1],params[2],params[3])] = params
            return None
        if query.startswith("INSERT INTO conversations_by_status"):
            self.status_index[(params[0],params[1],params[2],params[3],params[4])] = params
            return None
        if query.startswith("SELECT conversation_id,message_id,direction FROM mail_messages_by_mailbox"):
            row = self.emails.get((params[0],params[1],params[2]))
            return SimpleNamespace(one=lambda:row)
        if query.startswith("INSERT INTO mail_messages_by_mailbox") and "IF NOT EXISTS" in query:
            key = (params[0],params[1],params[2])
            if key in self.emails: return Lwt(False)
            self.emails[key] = SimpleNamespace(
                conversation_id=params[4],message_id=params[5],direction=params[6],
            )
            return Lwt(True)
        if query.startswith("SELECT message_id FROM messages_by_conversation"):
            row = self.messages.get((params[0],params[1],params[2]))
            return SimpleNamespace(one=lambda: SimpleNamespace(message_id=params[2]) if row else None)
        if query.startswith("INSERT INTO messages_by_conversation"):
            self.messages[(params[0],params[1],params[2])] = {
                "direction":params[3],"content":params[4],"message_type":params[5],
                "provider_message_id":params[6],"delivery_status":params[7],
                "metadata":params[8],"created_at":params[9],
            }
            return None
        if query.startswith("SELECT inbox_bucket,updated_at,status,priority,contact_id,external_contact_id,subject,last_message_preview,created_at,channel FROM conversations_by_id"):
            row = self.conversations.get((params[0],params[1]))
            if not row: return SimpleNamespace(one=lambda:None)
            value = SimpleNamespace(**{k:row.get(k) for k in (
                "inbox_bucket","updated_at","status","priority","contact_id",
                "external_contact_id","subject","last_message_preview","created_at","channel"
            )})
            return SimpleNamespace(one=lambda:value)
        if query.startswith("UPDATE conversations_by_id SET last_message_preview"):
            row = self.conversations[(params[3],params[4])]
            row["last_message_preview"],row["updated_at"],row["status"] = params[0],params[1],params[2]
            return None
        if query.startswith("DELETE FROM conversations_by_tenant"):
            self.tenant_index.pop((params[0],params[1],params[2],params[3]),None)
            return None
        if query.startswith("DELETE FROM conversations_by_status"):
            self.status_index.pop((params[0],params[1],params[2],params[3],params[4]),None)
            return None
        raise AssertionError("Unexpected query: " + query)


class FakeJmap:
    def __init__(self, base_url, api_key):
        self.base_url,self.api_key = base_url,api_key
        self.account_id = "stalwart-account"
        self.calls = []
        self.items = {
            "email-in": {
                "id":"email-in","threadId":"thread-1","mailboxIds":{"inbox":True},
                "receivedAt":"2026-12-31T10:00:00Z","from":[{"name":"Alice","email":"alice@example.net"}],
                "to":[{"email":"support@example.com"}],"subject":"Help needed","preview":"Hello support",
                "textBody":[{"partId":"p1","type":"text/plain"}],
                "bodyValues":{"p1":{"value":"Hello support, I need help."}},
            },
            "email-out": {
                "id":"email-out","threadId":"thread-1","mailboxIds":{"sent":True},
                "sentAt":"2026-12-31T10:05:00Z","from":[{"email":"support@example.com"}],
                "to":[{"email":"alice@example.net"}],"subject":"Re: Help needed","preview":"We can help",
                "textBody":[{"partId":"p2","type":"text/plain"}],
                "bodyValues":{"p2":{"value":"We can help you."}},
            },
        }
    def authenticate(self): return {"primaryAccounts":{"urn:ietf:params:jmap:mail":self.account_id}}
    def folders(self): return [{"id":"inbox","role":"inbox"},{"id":"sent","role":"sent"}]
    def email_state(self): return "state-0"
    def query_folder(self, folder_id, limit):
        return ["email-in"] if folder_id=="inbox" else ["email-out"]
    def get_emails(self, ids): return [self.items[x] for x in ids if x in self.items]
    def changes(self, state, limit):
        self.calls.append((state,limit))
        return {"created":["email-in","email-out"],"updated":[],"destroyed":[],
                "newState":"state-1","hasMoreChanges":False}


def test_mailbox_sync_imports_inbound_and_sent_messages_into_same_email_conversation(monkeypatch):
    import os
    from cryptography.fernet import Fernet
    tenant,mailbox = uuid4(),uuid4()
    session = FakeSession(tenant,mailbox)
    monkeypatch.setenv("STALWART_API_URL","https://mail.example.test")
    client = FakeJmap("https://mail.example.test","api-key")
    result = sync_mailbox_once(
        session,tenant,mailbox,"support@example.com","stalwart-account","API_key",
        now=datetime(2026,12,31,11,tzinfo=timezone.utc),
        client_factory=lambda *_:client,
    )
    assert result["processed"] == 2
    assert result["email_state"] == "state-1"
    assert len(session.conversations) == 1
    conversation = next(iter(session.conversations.values()))
    assert conversation["channel"] == "email"
    assert conversation["subject"] == "Help needed"
    assert conversation["external_contact_id"] == "alice@example.net"
    assert len(session.messages) == 2
    directions = {item["direction"] for item in session.messages.values()}
    assert directions == {"inbound","outbound"}
    assert session.credentials.email_state == "state-1"


def test_import_jmap_email_is_idempotent_for_same_stalwart_email_id():
    tenant,mailbox = uuid4(),uuid4()
    session = FakeSession(tenant,mailbox)
    item = {
        "id":"stable-jmap-id","threadId":"thread-a","mailboxIds":{"inbox":True},
        "receivedAt":"2026-12-31T10:00:00Z",
        "from":[{"email":"customer@example.net"}],"to":[{"email":"support@example.com"}],
        "subject":"Question","preview":"Preview",
        "textBody":[{"partId":"part"}],"bodyValues":{"part":{"value":"Hello"}},
    }
    first = import_jmap_email(session,tenant,mailbox,"support@example.com",item)
    second = import_jmap_email(session,tenant,mailbox,"support@example.com",item)
    assert first["inserted"] is True
    assert second["inserted"] is False
    assert first["conversation_id"] == second["conversation_id"]
    assert len(session.messages) == 1
    assert len(session.threads) == 1


def test_imported_emails_are_tenant_and_mailbox_partitioned():
    tenant, other_tenant, mailbox, other_mailbox = uuid4(),uuid4(),uuid4(),uuid4()
    s1 = FakeSession(tenant,mailbox)
    s2 = FakeSession(other_tenant,other_mailbox)
    item = {
        "id":"email-1","threadId":"thread-shared","mailboxIds":{"inbox":True},
        "receivedAt":"2026-12-31T10:00:00Z","from":[{"email":"alice@example.net"}],
        "to":[{"email":"support@example.com"}],"subject":"Tenant-safe","preview":"Message",
    }
    a = import_jmap_email(s1,tenant,mailbox,"support@example.com",item)
    b = import_jmap_email(s2,other_tenant,other_mailbox,"support@example.com",item)
    assert a["conversation_id"] != b["conversation_id"]
    assert len(s1.messages) == len(s2.messages) == 1


def test_sync_jmap_read_client_rejects_non_https_and_uses_bearer():
    import json
    import pytest
    from app.email_inbox_sync import JmapReadClient
    with pytest.raises(MailSyncError,match="HTTPS"):
        JmapReadClient("http://mail.example.test","secret")
    captured = {}
    class Response:
        def __enter__(self): return self
        def __exit__(self,*args): return False
        def read(self,_limit):
            return json.dumps({"primaryAccounts":{"urn:ietf:params:jmap:mail":"acc"},
                               "accounts":{"acc":{}}}).encode()
    def opener(request,timeout):
        captured["authorization"] = request.get_header("Authorization")
        return Response()
    client = JmapReadClient("https://mail.example.test","API_secret",opener=opener)
    client.authenticate()
    assert captured["authorization"] == "Bearer API_secret"
