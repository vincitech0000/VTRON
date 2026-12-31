import json
from datetime import datetime, timezone
from io import BytesIO
from types import SimpleNamespace
from urllib.error import HTTPError, URLError
from uuid import uuid4

import pytest

from app.campaign_dispatch import DispatchBlocked, ProviderSendRequest
from app.campaign_email_resend import (
    RESEND_EMAILS_URL,
    ResendEmailAdapter,
    ResendProviderError,
    create_tenant_resend_email_adapter,
)


class ConfigSession:
    def __init__(self, row):
        self.row = row
        self.calls = []

    def execute(self, query, params):
        self.calls.append((query, params))
        return SimpleNamespace(one=lambda: self.row)


class Resolver:
    def __init__(self, value):
        self.value = value
        self.calls = []

    def resolve(self, tenant_id, credential_ref):
        self.calls.append((tenant_id, credential_ref))
        return self.value


class FakeResponse:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, limit):
        return self.payload[:limit]


def send_request(channel="email"):
    return ProviderSendRequest(
        tenant_id=uuid4(), campaign_id=uuid4(), dispatch_id=uuid4(),
        contact_id=uuid4(), channel=channel, template_id=uuid4(),
        recipient="customer@example.com",
        variables={"subject": "Hello", "body": "Campaign message", "unsubscribe_url": "https://app.example.test/v1/campaign-unsubscribe?token=signed", "unsubscribe_page_url": "https://app.example.test/unsubscribe?token=signed"},
    )


def test_resend_sends_email_with_idempotency_key_and_returns_provider_id():
    captured = {}

    def opener(request, timeout):
        captured["url"] = request.full_url
        captured["headers"] = {key.casefold(): value for key, value in request.header_items()}
        captured["payload"] = json.loads(request.data.decode("utf-8"))
        captured["timeout"] = timeout
        return FakeResponse({"id": "re-message-123"})

    adapter = ResendEmailAdapter(
        {"api_key": "re_test_key", "from_email": "VYTRON <hello@example.test>"},
        opener=opener,
    )
    result = adapter.send_with_idempotency(send_request(), "stable-key-123")
    assert result.provider_message_id == "re-message-123"
    assert result.accepted_at.tzinfo == timezone.utc
    assert captured["url"] == RESEND_EMAILS_URL
    assert captured["headers"]["authorization"] == "Bearer re_test_key"
    assert captured["headers"]["idempotency-key"] == "stable-key-123"
    assert captured["payload"]["to"] == ["customer@example.com"]
    assert captured["payload"]["subject"] == "Hello"
    assert captured["payload"]["text"] == "Campaign message\n\nUnsubscribe: https://app.example.test/unsubscribe?token=signed"
    assert captured["payload"]["headers"]["List-Unsubscribe"] == "<https://app.example.test/v1/campaign-unsubscribe?token=signed>"
    assert captured["payload"]["headers"]["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert captured["timeout"] == 10


def test_resend_refuses_email_without_signed_unsubscribe_urls():
    adapter=ResendEmailAdapter(
        {"api_key":"re_test_key","from_email":"hello@example.test"},
        opener=lambda *args,**kwargs:pytest.fail("must not call API"),
    )
    request=send_request()
    request.variables["unsubscribe_url"]="https://app.example.test/v1/campaign-unsubscribe?token=signed"
    request.variables.pop("unsubscribe_page_url",None)
    with pytest.raises(DispatchBlocked,match="visible link"):
        adapter.send_with_idempotency(request,"stable-key")


def test_resend_refuses_non_idempotent_send_and_non_email_channel():
    adapter = ResendEmailAdapter(
        {"api_key": "re_test_key", "from_email": "hello@example.test"},
        opener=lambda *args, **kwargs: pytest.fail("must not call API"),
    )
    with pytest.raises(DispatchBlocked, match="send_with_idempotency"):
        adapter.send(send_request())
    with pytest.raises(DispatchBlocked, match="only supports Email"):
        adapter.send_with_idempotency(send_request("telegram"), "stable-key")


def test_resend_requires_valid_message_content_and_idempotency_key():
    adapter = ResendEmailAdapter(
        {"api_key": "re_test_key", "from_email": "hello@example.test"},
        opener=lambda *args, **kwargs: pytest.fail("must not call API"),
    )
    with pytest.raises(DispatchBlocked, match="idempotency key"):
        adapter.send_with_idempotency(send_request(), "")
    with pytest.raises(DispatchBlocked, match="idempotency key"):
        adapter.send_with_idempotency(send_request(), "x" * 257)


@pytest.mark.parametrize(
    "error,expected",
    [
        (HTTPError(RESEND_EMAILS_URL, 429, "rate limited", {}, BytesIO(b"{}")), "rate_limited"),
        (HTTPError(RESEND_EMAILS_URL, 503, "unavailable", {}, BytesIO(b"{}")), "provider_unavailable"),
        (TimeoutError("timed out"), "timeout"),
        (URLError("offline"), "temporary_network_error"),
    ],
)
def test_resend_classifies_only_transient_failures_for_retry(error, expected):
    def opener(*args, **kwargs):
        raise error

    adapter = ResendEmailAdapter(
        {"api_key": "re_test_key", "from_email": "hello@example.test"},
        opener=opener,
    )
    with pytest.raises(ResendProviderError) as caught:
        adapter.send_with_idempotency(send_request(), "stable-key")
    assert caught.value.error_code == expected


def test_resend_treats_conflict_as_reconciliation_not_automatic_retry():
    error = HTTPError(RESEND_EMAILS_URL, 409, "conflict", {}, BytesIO(b"{}"))
    adapter = ResendEmailAdapter(
        {"api_key": "re_test_key", "from_email": "hello@example.test"},
        opener=lambda *args, **kwargs: (_ for _ in ()).throw(error),
    )
    with pytest.raises(DispatchBlocked, match="no automatic retry"):
        adapter.send_with_idempotency(send_request(), "stable-key")


def test_resend_requires_a_provider_message_id_in_success_response():
    adapter = ResendEmailAdapter(
        {"api_key": "re_test_key", "from_email": "hello@example.test"},
        opener=lambda *args, **kwargs: FakeResponse({"ok": True}),
    )
    with pytest.raises(ResendProviderError) as caught:
        adapter.send_with_idempotency(send_request(), "stable-key")
    assert caught.value.error_code == "provider_unavailable"


def test_tenant_resend_adapter_uses_tenant_scoped_secret_reference():
    tenant = uuid4()
    row = SimpleNamespace(
        provider="resend", credential_ref=f"env://{tenant}/RESEND_CONFIG",
        enabled=True, updated_at=datetime.now(timezone.utc),
    )
    session = ConfigSession(row)
    resolver = Resolver(json.dumps({
        "api_key": "re_tenant_key",
        "from_email": "VYTRON <hello@example.test>",
    }))
    adapter = create_tenant_resend_email_adapter(session, tenant, resolver)
    assert adapter.provider_name == "resend"
    assert adapter.supports_idempotency is True
    assert resolver.calls == [(tenant, row.credential_ref)]
    assert session.calls[0][1] == (tenant, "email")


def test_tenant_resend_adapter_rejects_disabled_or_mismatched_provider():
    tenant = uuid4()
    disabled = SimpleNamespace(
        provider="resend", credential_ref=f"env://{tenant}/RESEND_CONFIG",
        enabled=False, updated_at=None,
    )
    with pytest.raises(DispatchBlocked, match="not enabled"):
        create_tenant_resend_email_adapter(ConfigSession(disabled), tenant, Resolver("{}"))
    wrong = SimpleNamespace(
        provider="smtp", credential_ref=f"env://{tenant}/SMTP_CONFIG",
        enabled=True, updated_at=None,
    )
    with pytest.raises(DispatchBlocked, match="not Resend"):
        create_tenant_resend_email_adapter(ConfigSession(wrong), tenant, Resolver("{}"))


import base64
import hashlib
import hmac
import time


def _svix_headers(secret, body, event_id="evt_test_123", timestamp=None):
    timestamp = int(time.time()) if timestamp is None else int(timestamp)
    secret_bytes = base64.b64decode(secret[len("whsec_"):])
    signed = f"{event_id}.{timestamp}.".encode("utf-8") + body
    signature = base64.b64encode(
        hmac.new(secret_bytes, signed, hashlib.sha256).digest()
    ).decode("ascii")
    return {
        "Svix-Id": event_id,
        "Svix-Timestamp": str(timestamp),
        "Svix-Signature": f"v1,{signature}",
    }


def test_resend_webhook_verifies_raw_body_and_normalizes_delivery_event():
    secret = "whsec_" + base64.b64encode(b"tenant signing secret").decode("ascii")
    body = json.dumps({
        "type": "email.delivered",
        "created_at": "2026-12-30T04:00:00.000Z",
        "data": {"email_id": "re_message_123", "to": ["customer@example.com"]},
    }, separators=(",", ":")).encode("utf-8")
    adapter = ResendEmailAdapter({
        "api_key": "re_test_key",
        "from_email": "hello@example.test",
        "webhook_secret": secret,
    })
    event = adapter.verify_webhook(_svix_headers(secret, body), body)
    assert event.provider_event_id == "evt_test_123"
    assert event.provider_message_id == "re_message_123"
    assert event.event_type == "email.delivered"
    assert event.occurred_at == datetime(2026, 12, 30, 4, 0, tzinfo=timezone.utc)
    assert event.raw_payload["type"] == "email.delivered"


def test_resend_webhook_rejects_tampered_raw_body():
    secret = "whsec_" + base64.b64encode(b"tenant signing secret").decode("ascii")
    body = b'{"type":"email.delivered","data":{"email_id":"re_123"}}'
    headers = _svix_headers(secret, body)
    adapter = ResendEmailAdapter({
        "api_key": "re_test_key", "from_email": "hello@example.test",
        "webhook_secret": secret,
    })
    with pytest.raises(DispatchBlocked, match="signature verification failed"):
        adapter.verify_webhook(headers, body + b" ")


def test_resend_webhook_rejects_stale_svix_timestamp():
    secret = "whsec_" + base64.b64encode(b"tenant signing secret").decode("ascii")
    body = b'{"type":"email.delivered","created_at":"2026-12-30T04:00:00Z","data":{"email_id":"re_123"}}'
    headers = _svix_headers(secret, body, timestamp=int(time.time()) - 3600)
    adapter = ResendEmailAdapter({
        "api_key": "re_test_key", "from_email": "hello@example.test",
        "webhook_secret": secret,
    })
    with pytest.raises(DispatchBlocked, match="signature verification failed"):
        adapter.verify_webhook(headers, body)


def test_resend_webhook_ignores_valid_unsupported_event():
    secret = "whsec_" + base64.b64encode(b"tenant signing secret").decode("ascii")
    body = json.dumps({
        "type": "domain.created", "created_at": "2026-12-30T04:00:00Z", "data": {},
    }).encode()
    adapter = ResendEmailAdapter({
        "api_key": "re_test_key", "from_email": "hello@example.test",
        "webhook_secret": secret,
    })
    assert adapter.verify_webhook(_svix_headers(secret, body), body) is None


def test_resend_webhook_requires_tenant_signing_secret():
    adapter = ResendEmailAdapter({
        "api_key": "re_test_key", "from_email": "hello@example.test",
    })
    with pytest.raises(DispatchBlocked, match="signing secret"):
        adapter.verify_webhook({}, b'{"type":"email.delivered"}')


def test_tenant_resend_builder_preserves_webhook_secret():
    tenant = uuid4()
    secret = "whsec_" + base64.b64encode(b"tenant signing secret").decode("ascii")
    row = SimpleNamespace(
        provider="resend", credential_ref=f"env://{tenant}/RESEND_CONFIG",
        enabled=True, updated_at=datetime.now(timezone.utc),
    )
    resolver = Resolver(json.dumps({
        "api_key": "re_tenant_key",
        "from_email": "hello@example.test",
        "webhook_secret": secret,
    }))
    adapter = create_tenant_resend_email_adapter(ConfigSession(row), tenant, resolver)
    assert adapter.webhook_secret == secret


def test_resend_webhook_rejects_oversized_body_before_signature_verification():
    secret = "whsec_" + base64.b64encode(b"tenant signing secret").decode("ascii")
    adapter = ResendEmailAdapter({
        "api_key": "re_test_key", "from_email": "hello@example.test",
        "webhook_secret": secret,
    })
    with pytest.raises(DispatchBlocked, match="empty or too large"):
        adapter.verify_webhook({}, b"x" * (1024 * 1024 + 1))


def test_resend_webhook_rejects_non_utf8_body_before_signature_verification():
    secret = "whsec_" + base64.b64encode(b"tenant signing secret").decode("ascii")
    adapter = ResendEmailAdapter({
        "api_key": "re_test_key", "from_email": "hello@example.test",
        "webhook_secret": secret,
    })
    headers = {"svix-id": "evt-invalid-utf8", "svix-timestamp": str(int(time.time())),
               "svix-signature": "v1,invalid"}
    with pytest.raises(DispatchBlocked, match="must be UTF-8"):
        adapter.verify_webhook(headers, b"\\xff")
