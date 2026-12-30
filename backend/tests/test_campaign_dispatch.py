from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.campaign_dispatch import (
    DispatchBlocked,
    check_approved_template,
    check_recipient_consent,
    evaluate_recipient,
    idempotency_shard,
    recipient_idempotency_key,
    require_provider_configuration,
    get_provider_adapter,
    register_provider_adapter,
    clear_provider_adapters_for_tests,
    reserve_dispatch,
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

    def execute(self, query, params=None):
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


def test_shard_is_deterministic_and_bounded():
    key = recipient_idempotency_key(uuid4(), uuid4(), uuid4(), "email")
    assert idempotency_shard(key) == idempotency_shard(key)
    assert 0 <= idempotency_shard(key) < 64


def test_reservation_appends_lwt_and_outbox_in_one_batch(monkeypatch):
    from app import campaign_dispatch

    class FakeBatch:
        def __init__(self):
            self.statements = []

        def add(self, query, params):
            self.statements.append((query, params))

    monkeypatch.setattr(campaign_dispatch, "BatchStatement", FakeBatch)
    tenant, campaign, contact = uuid4(), uuid4(), uuid4()
    session = Session([SimpleNamespace(applied=True)])
    result = reserve_dispatch(
        session, tenant, campaign, contact, "email",
        {"template_id": str(uuid4())},
    )
    assert result.created is True
    assert len(session.calls) == 3
    batch = session.calls[0][0]
    assert len(batch.statements) == 2
    assert "IF NOT EXISTS" in batch.statements[0][0]
    assert "campaign_dispatch_outbox_by_shard" in batch.statements[1][0]
    assert batch.statements[0][1][0] == batch.statements[1][1][0]


def test_duplicate_reservation_returns_existing_dispatch_without_new_outbox():
    tenant, campaign, contact, dispatch_id = uuid4(), uuid4(), uuid4(), uuid4()
    session = Session([
        SimpleNamespace(applied=False),
        SimpleNamespace(dispatch_id=dispatch_id),
    ])
    result = reserve_dispatch(session, tenant, campaign, contact, "email", {})
    assert result.created is False
    assert result.dispatch_id == dispatch_id
    assert len(session.calls) == 4


def test_consent_must_be_explicitly_granted():
    tenant, contact = uuid4(), uuid4()
    session = Session([SimpleNamespace(consent_status="withdrawn")])
    result = check_recipient_consent(session, tenant, contact, "whatsapp")
    assert result.eligible is False
    assert result.reason == "channel_consent_not_granted"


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


def test_no_adapter_is_registered_even_when_provider_is_configured(monkeypatch):
    monkeypatch.setenv("VYTRON_EMAIL_ENABLED", "true")
    monkeypatch.setenv("VYTRON_EMAIL_PROVIDER", "example")
    monkeypatch.setenv("VYTRON_EMAIL_CREDENTIALS_REF", "secret://tenant/email")
    clear_provider_adapters_for_tests()
    with pytest.raises(DispatchBlocked):
        get_provider_adapter("email")


def test_adapter_registry_rejects_unsupported_channels():
    class BadAdapter:
        provider_name = "bad"
        supported_channels = {"carrier-pigeon"}
    clear_provider_adapters_for_tests()
    with pytest.raises(ValueError):
        register_provider_adapter(BadAdapter())
    clear_provider_adapters_for_tests()

import hashlib
import hmac
from datetime import datetime, timezone

from app.campaign_dispatch import (
    VerifiedDeliveryEvent,
    reserve_verified_webhook_event,
    verify_hmac_sha256_webhook,
)


def _signed_headers(secret, body, timestamp):
    signed = str(timestamp).encode("ascii") + b"." + body
    signature = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    return {
        "X-VYTRON-Timestamp": str(timestamp),
        "X-VYTRON-Signature": "sha256=" + signature,
    }


def test_timestamped_webhook_signature_accepts_valid_payload():
    body = b'{"id":"evt-1"}'
    headers = _signed_headers("test-secret", body, 1_800_000_000)
    assert verify_hmac_sha256_webhook(
        "test-secret", headers, body, now_epoch=1_800_000_000
    )


def test_webhook_signature_rejects_tampering_and_wrong_secret():
    body = b'{"id":"evt-1"}'
    headers = _signed_headers("test-secret", body, 1_800_000_000)
    assert not verify_hmac_sha256_webhook(
        "wrong-secret", headers, body, now_epoch=1_800_000_000
    )
    assert not verify_hmac_sha256_webhook(
        "test-secret", headers, b'{"id":"evt-2"}', now_epoch=1_800_000_000
    )


def test_webhook_signature_rejects_stale_timestamp():
    body = b'{"id":"evt-1"}'
    headers = _signed_headers("test-secret", body, 1_800_000_000)
    assert not verify_hmac_sha256_webhook(
        "test-secret", headers, body, now_epoch=1_800_000_400
    )


def test_webhook_signature_rejects_missing_headers():
    assert not verify_hmac_sha256_webhook("test-secret", {}, b"payload")


def test_verified_webhook_is_deduplicated_with_outbox(monkeypatch):
    from app import campaign_dispatch

    class FakeBatch:
        def __init__(self):
            self.statements = []

        def add(self, query, params):
            self.statements.append((query, params))

    monkeypatch.setattr(campaign_dispatch, "BatchStatement", FakeBatch)
    tenant = uuid4()
    event = VerifiedDeliveryEvent(
        provider_event_id="provider-event-1",
        provider_message_id="provider-message-1",
        event_type="delivered",
        occurred_at=datetime.now(timezone.utc),
        raw_payload={"delivery": "ok"},
    )
    session = Session([SimpleNamespace(applied=True)])
    assert reserve_verified_webhook_event(session, tenant, "example", event) is True
    batch = session.calls[0][0]
    assert len(batch.statements) == 2
    assert "IF NOT EXISTS" in batch.statements[0][0]
    assert "campaign_dispatch_outbox_by_shard" in batch.statements[1][0]
    assert batch.statements[0][1][0] == batch.statements[1][1][0]


def test_duplicate_webhook_event_is_not_reenqueued(monkeypatch):
    from app import campaign_dispatch

    class FakeBatch:
        def add(self, query, params):
            pass

    monkeypatch.setattr(campaign_dispatch, "BatchStatement", FakeBatch)
    event = VerifiedDeliveryEvent(
        provider_event_id="provider-event-1",
        provider_message_id="provider-message-1",
        event_type="delivered",
        occurred_at=datetime.now(timezone.utc),
        raw_payload={},
    )
    session = Session([SimpleNamespace(applied=False)])
    assert reserve_verified_webhook_event(session, uuid4(), "example", event) is False


from app.campaign_dispatch import apply_verified_delivery_event


def _delivery_payload(event_type="delivered"):
    return {
        "tenant_id": str(uuid4()),
        "provider": "example",
        "provider_event_id": "event-unique-1",
        "provider_message_id": "message-unique-1",
        "delivery_event_type": event_type,
        "occurred_at": datetime.now(timezone.utc).isoformat(),
        "raw_payload": {},
    }


def test_delivery_event_is_correlated_and_updates_both_dispatch_projections():
    tenant = uuid4()
    payload = _delivery_payload("delivered")
    payload["tenant_id"] = str(tenant)
    dispatch_id, campaign_id = uuid4(), uuid4()
    session = Session([
        SimpleNamespace(dispatch_id=dispatch_id, campaign_id=campaign_id),
        None,
        SimpleNamespace(applied=True),
        SimpleNamespace(processed=False),
        SimpleNamespace(status="sent"),
        None, None, None,
    ])
    result = apply_verified_delivery_event(session, payload)
    assert result["applied"] is True
    assert result["status"] == "delivered"
    updates = [query for query, _ in session.calls if isinstance(query, str) and query.startswith("UPDATE")]
    assert len(updates) == 3
    assert "campaign_dispatch_by_id" in updates[0]
    assert "campaign_dispatch_by_campaign" in updates[1]
    assert "campaign_delivery_event_processing_by_dispatch" in updates[2]


def test_duplicate_processed_delivery_event_is_ignored():
    dispatch_id = uuid4()
    payload = _delivery_payload()
    session = Session([
        SimpleNamespace(dispatch_id=dispatch_id, campaign_id=uuid4()),
        SimpleNamespace(processed=True),
    ])
    result = apply_verified_delivery_event(session, payload)
    assert result["duplicate"] is True
    assert len(session.calls) == 2


def test_old_sent_callback_cannot_downgrade_delivered_dispatch():
    dispatch_id, campaign_id = uuid4(), uuid4()
    payload = _delivery_payload("sent")
    session = Session([
        SimpleNamespace(dispatch_id=dispatch_id, campaign_id=campaign_id),
        None,
        SimpleNamespace(applied=True),
        SimpleNamespace(processed=False),
        SimpleNamespace(status="delivered"),
        None, None, None,
    ])
    apply_verified_delivery_event(session, payload)
    update = next(
        params for query, params in session.calls
        if isinstance(query, str) and query.startswith("UPDATE campaign_dispatch_by_id")
    )
    assert update[0] == "delivered"
    query = next(query for query, _ in session.calls if isinstance(query, str) and query.startswith("UPDATE campaign_dispatch_by_id"))
    assert "delivered_at" not in query


from app.campaign_dispatch import DispatchBlocked, schedule_dispatch_retry


def test_retry_scheduler_uses_capped_exponential_backoff():
    from datetime import timedelta
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    session = Session([])
    due = schedule_dispatch_retry(
        session, uuid4(), uuid4(), uuid4(), 3, "rate_limited", now
    )
    assert due == now + timedelta(seconds=120)
    query, params = session.calls[0]
    assert "campaign_dispatch_retry_by_shard" in query
    assert params[1] == due
    assert params[5] == 3
    assert len(session.calls) == 3
    assert "UPDATE campaign_dispatch_by_id" in session.calls[1][0]
    assert "UPDATE campaign_dispatch_by_campaign" in session.calls[2][0]


def test_retry_scheduler_rejects_permanent_errors_and_exhausted_attempts():
    session = Session([])
    with pytest.raises(DispatchBlocked):
        schedule_dispatch_retry(session, uuid4(), uuid4(), uuid4(), 1, "invalid_recipient")
    with pytest.raises(DispatchBlocked):
        schedule_dispatch_retry(session, uuid4(), uuid4(), uuid4(), 6, "timeout")
    assert session.calls == []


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
    prepared = prepare_campaign_dispatch_attempt(Session(rows), tenant, dispatch_id)
    assert prepared.request.recipient is None