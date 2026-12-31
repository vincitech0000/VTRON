from datetime import datetime, timedelta, timezone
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
    import json
    queued_event = json.loads(batch.statements[1][1][-1])
    assert queued_event["event_type"] == "campaign.dispatch.queued"
    assert queued_event["tenant_id"] == str(tenant)
    assert queued_event["dispatch_id"] == str(result.dispatch_id)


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
    session = Session([SimpleNamespace(channel="email", status="approved", subject="Approved subject", body="Approved body")])
    result = check_approved_template(
        session, tenant, "email", {"template_id": str(template), "subject":"Approved subject", "body":"Approved body"}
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


@pytest.mark.parametrize(
    "event_type,target_status",
    [
        ("email.sent", "sent"),
        ("email.delivery_delayed", "sent"),
        ("email.delivered", "delivered"),
        ("email.opened", "delivered"),
        ("email.bounced", "failed"),
        ("email.failed", "failed"),
        ("email.suppressed", "suppressed"),
    ],
)
def test_resend_delivery_event_types_map_to_monotonic_statuses(event_type, target_status):
    from app.campaign_dispatch import DELIVERY_EVENT_STATUS
    assert DELIVERY_EVENT_STATUS[event_type] == target_status


from datetime import timedelta
from app.campaign_dispatch import withdraw_email_consent_for_complaint


def test_resend_complaint_withdraws_previously_granted_email_consent():
    tenant, contact = uuid4(), uuid4()
    complaint_at = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    prior_update = complaint_at - timedelta(days=1)
    session = Session([
        SimpleNamespace(consent_status="granted", updated_at=prior_update),
        SimpleNamespace(applied=True),
    ])
    assert withdraw_email_consent_for_complaint(
        session, tenant, contact, complaint_at
    ) is True
    query, params = session.calls[1]
    assert "IF consent_status=%s AND updated_at=%s" in query
    assert params[0:4] == (
        "withdrawn", "resend_webhook_complaint", complaint_at, complaint_at
    )
    assert params[-2:] == ("granted", prior_update)


def test_delayed_resend_complaint_does_not_overwrite_newer_manual_reconsent():
    tenant, contact = uuid4(), uuid4()
    complaint_at = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    later_manual_grant = complaint_at + timedelta(hours=2)
    session = Session([
        SimpleNamespace(consent_status="granted", updated_at=later_manual_grant),
    ])
    assert withdraw_email_consent_for_complaint(
        session, tenant, contact, complaint_at
    ) is False
    assert len(session.calls) == 1


def test_resend_complaint_inserts_withdrawn_consent_when_no_row_exists():
    tenant, contact = uuid4(), uuid4()
    complaint_at = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    session = Session([None, SimpleNamespace(applied=True)])
    assert withdraw_email_consent_for_complaint(
        session, tenant, contact, complaint_at
    ) is True
    query, params = session.calls[1]
    assert "IF NOT EXISTS" in query
    assert params[0:5] == (
        tenant, contact, "email", "withdrawn", "resend_webhook_complaint"
    )


def test_complaint_does_not_change_already_withdrawn_or_denied_consent():
    tenant, contact = uuid4(), uuid4()
    complaint_at = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    for status in ("withdrawn", "denied", "unknown"):
        session = Session([SimpleNamespace(
            consent_status=status, updated_at=complaint_at - timedelta(days=1)
        )])
        assert withdraw_email_consent_for_complaint(
            session, tenant, contact, complaint_at
        ) is False
        assert len(session.calls) == 1


def test_resend_complaint_event_withdraws_consent_and_keeps_event_name(monkeypatch):
    from app import campaign_dispatch

    class FakeBatch:
        def __init__(self):
            self.statements = []

        def add(self, query, params):
            self.statements.append((query, params))

    monkeypatch.setattr(campaign_dispatch, "BatchStatement", FakeBatch)
    tenant, contact = uuid4(), uuid4()
    dispatch_id, campaign_id = uuid4(), uuid4()
    payload = _delivery_payload("email.complained")
    payload["tenant_id"] = str(tenant)
    payload["provider"] = "resend"
    withdrawn = []
    monkeypatch.setattr(
        campaign_dispatch, "withdraw_email_consent_for_complaint",
        lambda session, tenant_id, contact_id, occurred_at: withdrawn.append(
            (tenant_id, contact_id, occurred_at)
        ) or True,
    )
    session = Session([
        SimpleNamespace(dispatch_id=dispatch_id, campaign_id=campaign_id),
        None,
        SimpleNamespace(applied=True),
        SimpleNamespace(processed=False),
        SimpleNamespace(status="sent", contact_id=contact),
    ])
    result = campaign_dispatch.apply_verified_delivery_event(session, payload)
    assert result["status"] == "delivered"
    assert withdrawn == [(
        tenant, contact, datetime.fromisoformat(payload["occurred_at"])
    )]
    batch = session.calls[2][0]
    assert batch.statements[0][1][4] == "email.complained"
    assert batch.statements[1][1][3] == "email.complained"


from app.campaign_dispatch import (
    claim_delivery_event_processing,
    verify_delivery_event_claim,
    defer_delivery_event_claim,
    DeliveryEventClaim,
)


def test_delivery_event_claim_first_claim_uses_lwt():
    tenant, dispatch = uuid4(), uuid4()
    now = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    session = Session([
        SimpleNamespace(processed=False),
        None,
        SimpleNamespace(applied=True),
    ])
    claim = claim_delivery_event_processing(
        session, tenant, dispatch, "event-1", "worker-a", now=now
    )
    assert claim is not None
    assert claim.attempts == 1
    assert claim.lease_until == now + timedelta(seconds=60)
    assert "IF NOT EXISTS" in session.calls[2][0]
    assert session.calls[2][1][3] == "worker-a"


def test_delivery_event_claim_blocks_a_second_worker_until_expiry():
    tenant, dispatch = uuid4(), uuid4()
    now = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    session = Session([
        SimpleNamespace(processed=False),
        SimpleNamespace(
            lease_token=uuid4(),
            lease_until=now + timedelta(seconds=20),
            attempts=1,
        ),
    ])
    claim = claim_delivery_event_processing(
        session, tenant, dispatch, "event-1", "worker-b", now=now
    )
    assert claim is None
    assert len(session.calls) == 2


def test_expired_delivery_event_claim_can_be_taken_over_with_cas():
    tenant, dispatch = uuid4(), uuid4()
    now = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    old_token = uuid4()
    old_until = now - timedelta(seconds=1)
    session = Session([
        SimpleNamespace(processed=False),
        SimpleNamespace(lease_token=old_token, lease_until=old_until, attempts=2),
        SimpleNamespace(applied=True),
    ])
    claim = claim_delivery_event_processing(
        session, tenant, dispatch, "event-1", "worker-b", now=now
    )
    assert claim is not None
    assert claim.attempts == 3
    assert "IF lease_token=%s AND lease_until=%s" in session.calls[2][0]
    assert session.calls[2][1][-2:] == (old_token, old_until)


def test_delivery_event_claim_refuses_completed_processing_rows():
    tenant, dispatch = uuid4(), uuid4()
    session = Session([SimpleNamespace(processed=True)])
    assert claim_delivery_event_processing(
        session, tenant, dispatch, "event-1", "worker-a"
    ) is None
    assert len(session.calls) == 1


def test_delivery_event_claim_verification_checks_token_and_deadline():
    tenant, dispatch = uuid4(), uuid4()
    now = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    claim = DeliveryEventClaim(
        tenant, dispatch, "event-1", "worker-a", uuid4(),
        now + timedelta(seconds=30), 1,
    )
    session = Session([
        SimpleNamespace(lease_token=claim.lease_token, lease_until=claim.lease_until),
    ])
    assert verify_delivery_event_claim(session, claim, now=now)
    expired_session = Session([
        SimpleNamespace(lease_token=claim.lease_token, lease_until=claim.lease_until),
    ])
    assert not verify_delivery_event_claim(
        expired_session, claim, now=now + timedelta(seconds=31)
    )


def test_delivery_event_failure_persists_error_and_bounded_retry_delay():
    tenant, dispatch = uuid4(), uuid4()
    now = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    claim = DeliveryEventClaim(
        tenant, dispatch, "event-1", "worker-a", uuid4(),
        now + timedelta(seconds=60), 3,
    )
    session = Session([
        SimpleNamespace(
            lease_token=claim.lease_token,
            lease_until=claim.lease_until,
        ),
        SimpleNamespace(applied=True),
        None,
    ])
    deferral = defer_delivery_event_claim(
        session, claim, "temporary projection error", now=now
    )
    assert deferral.retry_at == now + timedelta(seconds=20)
    assert deferral.terminal is False
    assert "SELECT lease_token,lease_until" in session.calls[0][0]
    assert "SET lease_until=%s,worker_id=%s" in session.calls[1][0]
    assert "IF lease_token=%s" in session.calls[1][0]
    assert session.calls[1][1][0] == deferral.retry_at
    assert session.calls[1][1][1] is None
    assert "SET attempts=%s,last_error=%s" in session.calls[2][0]


from app.campaign_dispatch import prepare_delivery_event_processing_record


def test_prepare_delivery_event_reserves_pending_ledger_and_history_once(monkeypatch):
    from app import campaign_dispatch

    class FakeBatch:
        def __init__(self):
            self.statements = []
        def add(self, query, params):
            self.statements.append((query, params))

    monkeypatch.setattr(campaign_dispatch, "BatchStatement", FakeBatch)
    tenant, campaign, dispatch = uuid4(), uuid4(), uuid4()
    received_at = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    payload = {
        "tenant_id": str(tenant),
        "campaign_id": str(campaign),
        "provider": "resend",
        "provider_event_id": "svix-event-1",
        "provider_message_id": "re-message-1",
        "delivery_event_type": "email.delivered",
        "occurred_at": (received_at - timedelta(minutes=1)).isoformat(),
        "received_at": received_at.isoformat(),
        "raw_payload": {},
    }
    session = Session([
        SimpleNamespace(dispatch_id=dispatch, campaign_id=campaign),
        None,
        SimpleNamespace(applied=True),
        SimpleNamespace(processed=False),
    ])
    result = prepare_delivery_event_processing_record(session, payload)
    assert result == {
        "tenant_id": tenant,
        "dispatch_id": dispatch,
        "provider_event_id": "svix-event-1",
        "processed": False,
        "terminal": False,
        "campaign_id": campaign,
    }
    batch = session.calls[2][0]
    assert len(batch.statements) == 2
    assert "IF NOT EXISTS" in batch.statements[0][0]
    assert "campaign_delivery_events_by_dispatch" in batch.statements[1][0]
    assert batch.statements[0][1][6] == received_at


def test_prepare_delivery_event_does_not_append_duplicate_history(monkeypatch):
    from app import campaign_dispatch

    monkeypatch.setattr(
        campaign_dispatch, "BatchStatement",
        lambda: pytest.fail("processed event must not be re-enqueued"),
    )
    tenant, campaign, dispatch = uuid4(), uuid4(), uuid4()
    payload = {
        "tenant_id": str(tenant), "provider": "resend",
        "provider_event_id": "svix-event-2",
        "provider_message_id": "re-message-2",
        "delivery_event_type": "email.delivered",
        "occurred_at": datetime.now(timezone.utc).isoformat(),
    }
    session = Session([
        SimpleNamespace(dispatch_id=dispatch, campaign_id=campaign),
        SimpleNamespace(processed=True),
    ])
    result = prepare_delivery_event_processing_record(session, payload)
    assert result["processed"] is True
    assert len(session.calls) == 2


def test_prepare_delivery_event_ignores_provider_message_outside_vytron():
    payload = {
        "tenant_id": str(uuid4()), "provider": "resend",
        "provider_event_id": "external-event",
        "provider_message_id": "external-message",
        "delivery_event_type": "email.delivered",
        "occurred_at": datetime.now(timezone.utc).isoformat(),
    }
    session = Session([None])
    result = prepare_delivery_event_processing_record(session, payload)
    assert result["unmatched"] is True
    assert result["processed"] is True
    assert len(session.calls) == 1


def test_delivery_callback_retry_limit_marks_event_terminal():
    from app.campaign_dispatch import (
        DeliveryEventClaim, DELIVERY_EVENT_MAX_ATTEMPTS,
        defer_delivery_event_claim,
    )
    tenant, dispatch = uuid4(), uuid4()
    now = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    claim = DeliveryEventClaim(
        tenant, dispatch, "terminal-event", "worker-a", uuid4(),
        now + timedelta(seconds=60), DELIVERY_EVENT_MAX_ATTEMPTS,
    )
    session = Session([
        SimpleNamespace(lease_token=claim.lease_token, lease_until=claim.lease_until),
        SimpleNamespace(applied=True),
        SimpleNamespace(applied=True),
    ])
    result = defer_delivery_event_claim(
        session, claim, "persistent callback storage failure", now=now
    )
    assert result.terminal is True
    assert result.retry_at is None
    assert "SET processed=%s" not in session.calls[0][0]
    assert "SET attempts=%s,last_error=%s,terminal=%s" in session.calls[1][0]
    assert session.calls[1][1][2] is True


def test_delivery_event_claim_does_not_claim_terminal_rows():
    tenant, dispatch = uuid4(), uuid4()
    now = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    session = Session([SimpleNamespace(processed=False, terminal=True)])
    assert claim_delivery_event_processing(
        session, tenant, dispatch, "terminal-event", "worker-a", now=now
    ) is None
    assert len(session.calls) == 1


def test_approved_email_template_requires_exact_approved_subject_and_body():
    tenant,template_id=uuid4(),uuid4()
    row=SimpleNamespace(channel="email",status="approved",subject="Welcome",body="Hello customer")
    session=Session([row])
    result=check_approved_template(session,tenant,"email",{
        "template_id":str(template_id),"subject":"Welcome","body":"Hello customer"
    })
    assert result.eligible
    assert result.template_id==template_id
    assert result.subject=="Welcome"
    assert result.body=="Hello customer"
    assert "subject,body" in session.calls[0][0]


def test_approved_email_template_rejects_content_that_differs_from_reviewed_version():
    tenant,template_id=uuid4(),uuid4()
    row=SimpleNamespace(channel="email",status="approved",subject="Approved",body="Approved body")
    result=check_approved_template(Session([row]),tenant,"email",{
        "template_id":str(template_id),"subject":"Changed","body":"Approved body"
    })
    assert not result.eligible
    assert result.reason=="template_content_mismatch"


def test_approved_email_template_requires_nonempty_subject_and_body():
    tenant,template_id=uuid4(),uuid4()
    row=SimpleNamespace(channel="email",status="approved",subject=None,body="Body")
    result=check_approved_template(Session([row]),tenant,"email",{
        "template_id":str(template_id),"subject":"Subject","body":"Body"
    })
    assert not result.eligible
    assert result.reason=="approved_email_template_missing_subject_or_body"
