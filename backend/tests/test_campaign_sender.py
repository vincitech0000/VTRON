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
                                                 "subject": "Approved subject", "body": "Approved body"})),
        SimpleNamespace(consent_status=consent),
        SimpleNamespace(channel="email", status=template_status, subject="Approved subject", body="Approved body"),
        SimpleNamespace(provider="smtp", credential_ref=f"env://{tenant}/SMTP",
                        enabled=enabled, updated_at=None),
    ]


def test_preflight_rechecks_campaign_consent_template_and_provider():
    tenant, dispatch_id, rows = _prepared_rows()
    prepared = prepare_campaign_dispatch_attempt(Session(rows), tenant, dispatch_id, Resolver())
    assert prepared.provider == "smtp"
    assert prepared.request.channel == "email"
    assert prepared.request.recipient == "customer@example.com"
    assert prepared.request.variables["subject"] == "Approved subject"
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


from datetime import datetime, timezone
from app.campaign_dispatch import ProviderSendResult
from app.campaign_send_claims import DispatchSendClaim
from app import campaign_sender


def _send_claim(tenant, dispatch):
    return DispatchSendClaim(
        shard=campaign_sender.dispatch_send_shard(tenant, dispatch),
        tenant_id=tenant,
        dispatch_id=dispatch,
        worker_id="sender-worker",
        lease_token=uuid4(),
        lease_until=datetime(2026, 12, 30, 12, 2, tzinfo=timezone.utc),
        claimed_at=datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc),
    )


def test_claimed_sender_rechecks_lease_preflight_and_records_provider_acceptance(monkeypatch):
    tenant, campaign_id, dispatch_id, contact_id = (uuid4() for _ in range(4))
    request = campaign_sender.ProviderSendRequest(
        tenant_id=tenant, campaign_id=campaign_id, dispatch_id=dispatch_id,
        contact_id=contact_id, channel="email", template_id=uuid4(),
        recipient="customer@example.com", variables={"subject": "Approved subject", "body": "Approved body"},
    )
    prepared = campaign_sender.PreparedCampaignDispatch(request, "resend", 1)
    claim = _send_claim(tenant, dispatch_id)
    verifies = []
    registered = []
    sent = ProviderSendResult("re-message-1", datetime(2026, 12, 30, 12, 1, tzinfo=timezone.utc))
    class IdempotentAdapter:
        provider_name = "resend"
        supports_idempotency = True
        idempotency_window_seconds = 86400
        def send_with_idempotency(self, request, idempotency_key):
            return sent
    adapter = IdempotentAdapter()

    monkeypatch.setattr(campaign_sender, "verify_dispatch_send_claim",
                        lambda *args, **kwargs: verifies.append(True) or True)
    monkeypatch.setattr(campaign_sender, "prepare_campaign_dispatch_attempt",
                        lambda *args, **kwargs: prepared)
    monkeypatch.setattr(campaign_sender, "send_prepared_campaign_dispatch",
                        lambda actual, adapter: sent)
    monkeypatch.setattr(campaign_sender, "register_provider_message",
                        lambda *args: registered.append(args))

    class Session:
        def __init__(self, rows):
            self.calls = []
            self.rows = iter(rows)

        def execute(self, query, params=None):
            self.calls.append((query, params))
            return SimpleNamespace(one=lambda: next(self.rows, None))

    session = Session([
        SimpleNamespace(applied=True),  # provider idempotency window
        SimpleNamespace(applied=True),  # durable attempt insert
        SimpleNamespace(applied=True),  # dispatch-by-id projection
        SimpleNamespace(applied=True),  # dispatch-by-campaign projection
        SimpleNamespace(applied=True),  # analytics write
        SimpleNamespace(applied=True),  # durable attempt finalization
    ])
    result = campaign_sender.send_claimed_campaign_dispatch(
        session, tenant, dispatch_id, claim, adapter,
        now=datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc),
    )
    assert result == sent
    assert len(verifies) == 3
    assert len(registered) == 1
    assert "campaign_provider_idempotency_windows_by_dispatch" in session.calls[0][0]
    assert "campaign_dispatch_attempts_by_dispatch" in session.calls[1][0]
    assert "campaign_dispatch_by_id" in session.calls[2][0]
    assert "campaign_dispatch_by_campaign" in session.calls[3][0]
    assert session.calls[2][1][0] == "sent"
    assert "campaign_delivery_analytics_by_tenant_day" in session.calls[4][0]
    assert session.calls[4][1][8] == "sent"
    assert "campaign_dispatch_attempts_by_dispatch" in session.calls[5][0]


def test_claimed_sender_rejects_a_claim_for_another_tenant_or_dispatch():
    tenant, dispatch_id = uuid4(), uuid4()
    wrong_claim = _send_claim(uuid4(), dispatch_id)
    session = Session([])
    with pytest.raises(DispatchBlocked, match="does not match"):
        campaign_sender.send_claimed_campaign_dispatch(
            session, tenant, dispatch_id, wrong_claim, object()
        )
    assert session.calls == []


def test_claimed_sender_stops_when_lease_is_not_live(monkeypatch):
    tenant, dispatch_id = uuid4(), uuid4()
    claim = _send_claim(tenant, dispatch_id)
    monkeypatch.setattr(campaign_sender, "verify_dispatch_send_claim", lambda *a, **k: False)
    monkeypatch.setattr(campaign_sender, "prepare_campaign_dispatch_attempt",
                        lambda *a, **k: pytest.fail("preflight must not run"))
    session = Session([])
    with pytest.raises(DispatchBlocked, match="expired"):
        campaign_sender.send_claimed_campaign_dispatch(
            session, tenant, dispatch_id, claim, object()
        )
    assert session.calls == []


def test_claimed_sender_rejects_provider_result_without_contract_type(monkeypatch):
    tenant, dispatch_id = uuid4(), uuid4()
    claim = _send_claim(tenant, dispatch_id)
    prepared = campaign_sender.PreparedCampaignDispatch(
        campaign_sender.ProviderSendRequest(
            tenant_id=tenant, campaign_id=uuid4(), dispatch_id=dispatch_id,
            contact_id=uuid4(), channel="email", template_id=uuid4(),
            recipient="customer@example.com", variables={"subject": "Approved subject", "body": "Approved body"},
        ),
        "resend", 1,
    )
    monkeypatch.setattr(campaign_sender, "verify_dispatch_send_claim", lambda *a, **k: True)
    monkeypatch.setattr(campaign_sender, "prepare_campaign_dispatch_attempt",
                        lambda *a, **k: prepared)
    monkeypatch.setattr(campaign_sender, "send_prepared_campaign_dispatch",
                        lambda *a, **k: {"provider_message_id": "not-a-contract-result"})
    class IdempotentAdapter:
        provider_name = "resend"
        supports_idempotency = True
        idempotency_window_seconds = 86400
        def send_with_idempotency(self, request, idempotency_key):
            return {"provider_message_id": "not-a-contract-result"}
    adapter = IdempotentAdapter()
    monkeypatch.setattr(campaign_sender, "register_provider_message",
                        lambda *a: pytest.fail("invalid result must not be persisted"))
    session = Session([
        SimpleNamespace(applied=True),  # provider idempotency window
        SimpleNamespace(applied=True),  # durable attempt insert
        SimpleNamespace(applied=True),  # mark invalid provider result unknown
    ])
    with pytest.raises(DispatchBlocked, match="invalid send result"):
        campaign_sender.send_claimed_campaign_dispatch(
            session, tenant, dispatch_id, claim, adapter
        )



def test_provider_acceptance_does_not_downgrade_callback_processed_status(monkeypatch):
    tenant, campaign_id, dispatch_id = uuid4(), uuid4(), uuid4()
    request = campaign_sender.ProviderSendRequest(
        tenant_id=tenant, campaign_id=campaign_id, dispatch_id=dispatch_id,
        contact_id=uuid4(), channel="email", template_id=uuid4(),
        recipient="customer@example.com", variables={"subject": "Hello", "body": "Welcome"},
    )
    prepared = campaign_sender.PreparedCampaignDispatch(request, "resend", 1)
    result = ProviderSendResult(
        "re-message-callback-race",
        datetime(2026, 12, 30, 12, 1, tzinfo=timezone.utc),
    )
    monkeypatch.setattr(campaign_sender, "register_provider_message", lambda *args: None)

    class Session:
        def __init__(self):
            self.rows = iter([
                SimpleNamespace(applied=False),
                SimpleNamespace(status="delivered", provider=None, provider_message_id=None),
                SimpleNamespace(applied=False),
                SimpleNamespace(status="delivered", provider=None, provider_message_id=None),
            ])
            self.calls = []

        def execute(self, query, params=None):
            self.calls.append((query, params))
            return SimpleNamespace(one=lambda: next(self.rows, None))

    session = Session()
    campaign_sender._mark_dispatch_provider_accepted(session, prepared, result)
    assert len(session.calls) == 5
    assert "campaign_delivery_analytics_by_tenant_day" in session.calls[4][0]
    assert "IF status=%s" in session.calls[0][0]
    assert "IF status=%s" in session.calls[2][0]


def test_prepared_email_dispatch_uses_template_approved_content():
    tenant,dispatch_id,rows=_prepared_rows()
    prepared=prepare_campaign_dispatch_attempt(Session(rows),tenant,dispatch_id,Resolver())
    assert prepared.request.variables=={"subject":"Approved subject","body":"Approved body"}
