import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.campaign_dispatch import DispatchBlocked
from app.campaign_sender import (
    prepare_campaign_dispatch_attempt,
    send_prepared_campaign_dispatch,
)


class Session:
    def __init__(self, rows):
        self.rows = iter(rows)
        self.calls = []

    def execute(self, query, params=None):
        self.calls.append((query, params))
        return SimpleNamespace(one=lambda: next(self.rows, None))


class Resolver:
    def __init__(self, recipient="customer@example.com"):
        self.recipient = recipient

    def __call__(self, session, tenant_id, contact_id, channel):
        return self.recipient


def _prepared_rows(status="sending", consent="granted", template_status="approved", enabled=True):
    tenant, campaign_id, dispatch_id, contact_id, template_id = (uuid4() for _ in range(5))
    return tenant, dispatch_id, [
        SimpleNamespace(campaign_id=campaign_id, contact_id=contact_id, channel="email",
                        status="queued", attempt_count=0, template_id=template_id),
        SimpleNamespace(channel="email", status=status,
                        content_json=json.dumps({"template_id": str(template_id),
                                                 "subject": "Hello", "body": "Welcome"})),
        SimpleNamespace(consent_status=consent),
        SimpleNamespace(channel="email", status=template_status),
        SimpleNamespace(provider="smtp", credential_ref=f"env://{tenant}/SMTP",
                        enabled=enabled, updated_at=None),
    ]


def test_preflight_rechecks_campaign_consent_template_and_provider():
    tenant, dispatch_id, rows = _prepared_rows()
    prepared = prepare_campaign_dispatch_attempt(Session(rows), tenant, dispatch_id, Resolver())
    assert prepared.provider == "smtp"
    assert prepared.request.channel == "email"
    assert prepared.request.recipient == "customer@example.com"
    assert prepared.request.variables["subject"] == "Hello"
    assert prepared.attempt_count == 1


@pytest.mark.parametrize("campaign_status", ["draft", "scheduled", "paused", "completed"])
def test_preflight_blocks_non_sending_campaign(campaign_status):
    tenant, dispatch_id, rows = _prepared_rows(status=campaign_status)
    with pytest.raises(DispatchBlocked, match="active sending state"):
        prepare_campaign_dispatch_attempt(Session(rows), tenant, dispatch_id, Resolver())


def test_preflight_blocks_withdrawn_consent():
    tenant, dispatch_id, rows = _prepared_rows(consent="withdrawn")
    with pytest.raises(DispatchBlocked, match="no longer eligible"):
        prepare_campaign_dispatch_attempt(Session(rows), tenant, dispatch_id, Resolver())


def test_preflight_blocks_unapproved_template():
    tenant, dispatch_id, rows = _prepared_rows(template_status="pending")
    with pytest.raises(DispatchBlocked, match="template is not eligible"):
        prepare_campaign_dispatch_attempt(Session(rows), tenant, dispatch_id, Resolver())


def test_preflight_blocks_disabled_provider():
    tenant, dispatch_id, rows = _prepared_rows(enabled=False)
    with pytest.raises(DispatchBlocked, match="not enabled"):
        prepare_campaign_dispatch_attempt(Session(rows), tenant, dispatch_id, Resolver())


def test_preflight_blocks_missing_recipient():
    tenant, dispatch_id, rows = _prepared_rows()
    with pytest.raises(DispatchBlocked, match="address is unavailable"):
        prepare_campaign_dispatch_attempt(Session(rows), tenant, dispatch_id, Resolver(None))


def test_preflight_blocks_telegram_without_chat_binding():
    tenant, dispatch_id, rows = _prepared_rows()
    rows[0].channel = "telegram"
    rows[1].channel = "telegram"
    rows[3].channel = "telegram"
    rows[1].content_json = rows[1].content_json.replace('"email"', '"telegram"')
    rows[4].provider = "telegram-bot"
    with pytest.raises(DispatchBlocked, match="address is unavailable"):
        prepare_campaign_dispatch_attempt(Session(rows), tenant, dispatch_id)

def test_sender_refuses_adapters_without_provider_idempotency():
    tenant, dispatch_id, rows = _prepared_rows()
    prepared = prepare_campaign_dispatch_attempt(Session(rows), tenant, dispatch_id, Resolver())

    class NonIdempotentAdapter:
        provider_name = "smtp"

        def send(self, request):
            raise AssertionError("must not call non-idempotent adapter")

    with pytest.raises(DispatchBlocked, match="does not guarantee idempotent"):
        send_prepared_campaign_dispatch(prepared, NonIdempotentAdapter())


def test_sender_refuses_adapter_provider_mismatch():
    tenant, dispatch_id, rows = _prepared_rows()
    prepared = prepare_campaign_dispatch_attempt(Session(rows), tenant, dispatch_id, Resolver())

    class Adapter:
        provider_name = "another-provider"
        supports_idempotency = True

        def send_with_idempotency(self, request, idempotency_key):
            raise AssertionError("must not call mismatched adapter")

    with pytest.raises(DispatchBlocked, match="does not match"):
        send_prepared_campaign_dispatch(prepared, Adapter())
