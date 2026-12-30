import asyncio
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app import campaign_webhooks


class FakeRequest:
    def __init__(self, body=b"{}", headers=None, session=None, chunks=None):
        self._body = body
        self.headers = headers or {}
        self.app = SimpleNamespace(
            state=SimpleNamespace(cassandra_session=session)
        )
        self._chunks = chunks

    async def stream(self):
        for chunk in (self._chunks if self._chunks is not None else [self._body]):
            yield chunk


class Adapter:
    def __init__(self, event=None, error=None):
        self.event = event
        self.error = error
        self.seen = None

    def verify_webhook(self, headers, body):
        self.seen = (headers, body)
        if self.error:
            raise self.error
        return self.event


def test_resend_webhook_reserves_only_verified_events(monkeypatch):
    tenant = uuid4()
    event = SimpleNamespace(provider_event_id="svix-event-1")
    adapter = Adapter(event)
    reserved = []
    monkeypatch.setattr(
        campaign_webhooks, "create_tenant_resend_email_adapter",
        lambda session, tenant_id, resolver: adapter,
    )
    monkeypatch.setattr(
        campaign_webhooks, "reserve_verified_webhook_event",
        lambda session, tenant_id, provider, verified: reserved.append(
            (session, tenant_id, provider, verified)
        ) or True,
    )
    session = object()
    request = FakeRequest(
        b'{"type":"email.delivered"}',
        {"svix-id":"svix-event-1","svix-timestamp":"1","svix-signature":"v1,test"},
        session,
    )
    result = asyncio.run(campaign_webhooks.receive_resend_webhook(str(tenant), request))
    assert result["accepted"] is True
    assert result["duplicate"] is False
    assert adapter.seen[1] == b'{"type":"email.delivered"}'
    assert reserved == [(session, tenant, "resend", event)]


def test_resend_webhook_returns_duplicate_success(monkeypatch):
    tenant = uuid4()
    adapter = Adapter(SimpleNamespace(provider_event_id="svix-duplicate"))
    monkeypatch.setattr(
        campaign_webhooks, "create_tenant_resend_email_adapter",
        lambda *args: adapter,
    )
    monkeypatch.setattr(
        campaign_webhooks, "reserve_verified_webhook_event",
        lambda *args: False,
    )
    request = FakeRequest(b'{"type":"email.delivered"}', {"svix-id":"e"}, session=object())
    result = asyncio.run(campaign_webhooks.receive_resend_webhook(str(tenant), request))
    assert result == {
        "accepted": True, "ignored": False, "duplicate": True,
        "provider_event_id": "svix-duplicate",
    }


def test_resend_webhook_invalid_signature_returns_401(monkeypatch):
    tenant = uuid4()
    adapter = Adapter(error=campaign_webhooks.DispatchBlocked("bad signature"))
    monkeypatch.setattr(
        campaign_webhooks, "create_tenant_resend_email_adapter",
        lambda *args: adapter,
    )
    monkeypatch.setattr(
        campaign_webhooks, "reserve_verified_webhook_event",
        lambda *args: pytest.fail("invalid webhook must not be persisted"),
    )
    request = FakeRequest(b"not-saved", {"svix-id":"bad"}, session=object())
    with pytest.raises(HTTPException) as caught:
        asyncio.run(campaign_webhooks.receive_resend_webhook(str(tenant), request))
    assert caught.value.status_code == 401


def test_resend_webhook_requires_tenant_configuration(monkeypatch):
    monkeypatch.setattr(
        campaign_webhooks, "create_tenant_resend_email_adapter",
        lambda *args: (_ for _ in ()).throw(campaign_webhooks.DispatchBlocked("not configured")),
    )
    request = FakeRequest(b'{"type":"email.delivered"}', session=object())
    with pytest.raises(HTTPException) as caught:
        asyncio.run(campaign_webhooks.receive_resend_webhook(str(uuid4()), request))
    assert caught.value.status_code == 503


def test_resend_webhook_enforces_body_size_limit_before_verification(monkeypatch):
    tenant = uuid4()
    adapter = Adapter(None)
    monkeypatch.setattr(
        campaign_webhooks, "create_tenant_resend_email_adapter",
        lambda *args: adapter,
    )
    request = FakeRequest(
        b"", chunks=[b"x" * campaign_webhooks.MAX_RESEND_WEBHOOK_BYTES, b"x"]
    )
    with pytest.raises(HTTPException) as caught:
        asyncio.run(campaign_webhooks.receive_resend_webhook(str(tenant), request))
    assert caught.value.status_code == 413
    assert adapter.seen is None


def test_resend_webhook_provider_config_storage_error_returns_503(monkeypatch):
    monkeypatch.setattr(
        campaign_webhooks, "create_tenant_resend_email_adapter",
        lambda *args: (_ for _ in ()).throw(RuntimeError("database connection failed")),
    )
    request = FakeRequest(b'{"type":"email.delivered"}', session=object())
    with pytest.raises(HTTPException) as caught:
        asyncio.run(campaign_webhooks.receive_resend_webhook(str(uuid4()), request))
    assert caught.value.status_code == 503
