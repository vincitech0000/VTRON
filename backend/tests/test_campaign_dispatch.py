from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.campaign_dispatch import (
    DispatchBlocked,
    check_approved_template,
    check_recipient_consent,
    evaluate_recipient,
    recipient_idempotency_key,
    require_provider_configuration,
)


class Result:
    def __init__(self, row=None):
        self.row = row

    def one(self):
        return self.row


class Session:
    def __init__(self, rows):
        self.rows = iter(rows)
        self.calls = []

    def execute(self, query, params):
        self.calls.append((query, params))
        return Result(next(self.rows, None))


def test_recipient_idempotency_key_is_stable_and_scoped():
    tenant, campaign, contact = uuid4(), uuid4(), uuid4()
    first = recipient_idempotency_key(tenant, campaign, contact, "email")
    assert first == recipient_idempotency_key(tenant, campaign, contact, "email")
    assert first != recipient_idempotency_key(tenant, uuid4(), contact, "email")
    assert first != recipient_idempotency_key(tenant, campaign, uuid4(), "email")


def test_idempotency_rejects_unknown_channel():
    with pytest.raises(ValueError):
        recipient_idempotency_key(uuid4(), uuid4(), uuid4(), "carrier-pigeon")


def test_consent_must_be_explicitly_granted():
    tenant, contact = uuid4(), uuid4()
    session = Session([SimpleNamespace(consent_status="withdrawn")])
    result = check_recipient_consent(session, tenant, contact, "whatsapp")
    assert result.eligible is False
    assert result.reason == "channel_consent_not_granted"
    assert session.calls[0][1] == (tenant, contact, "whatsapp")


def test_missing_consent_fails_closed():
    result = check_recipient_consent(Session([None]), uuid4(), uuid4(), "email")
    assert result.eligible is False


def test_template_must_be_tenant_owned_channel_matched_and_approved():
    tenant, template = uuid4(), uuid4()
    session = Session([SimpleNamespace(channel="email", status="approved")])
    result = check_approved_template(
        session, tenant, "email", {"template_id": str(template)}
    )
    assert result.eligible is True
    assert result.template_id == template
    assert session.calls[0][1] == (tenant, template)


def test_unapproved_template_is_blocked():
    session = Session([SimpleNamespace(channel="email", status="pending")])
    result = check_approved_template(
        session, uuid4(), "email", {"template_id": str(uuid4())}
    )
    assert result.eligible is False
    assert result.reason == "template_not_approved"


def test_dispatch_requires_consent_then_approved_template():
    tenant, contact, template = uuid4(), uuid4(), uuid4()
    session = Session([
        SimpleNamespace(consent_status="granted"),
        SimpleNamespace(channel="telegram", status="approved"),
    ])
    result = evaluate_recipient(
        session, tenant, contact, "telegram", {"template_id": str(template)}
    )
    assert result.eligible is True
    assert len(session.calls) == 2


def test_provider_configuration_is_disabled_by_default(monkeypatch):
    for key in (
        "VYTRON_EMAIL_ENABLED",
        "VYTRON_EMAIL_PROVIDER",
        "VYTRON_EMAIL_CREDENTIALS_REF",
    ):
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(DispatchBlocked):
        require_provider_configuration("email")
