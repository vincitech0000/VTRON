from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app import campaign_sender_worker as worker
from app.campaign_dispatch import DispatchBlocked
from app.campaign_email_resend import ResendProviderError
from app.campaign_sender import DispatchReconciliationError


class Session:
    def __init__(self, rows=()):
        self.rows = iter(rows)
        self.calls = []

    def execute(self, query, params=None):
        self.calls.append((query, params))
        return SimpleNamespace(one=lambda: next(self.rows, None))


def _dispatch_row(status="queued", attempts=0):
    return SimpleNamespace(
        campaign_id=uuid4(), status=status, attempt_count=attempts
    )


def test_process_event_ignores_other_campaign_topic_events():
    assert worker.process_dispatch_event(
        None, {"event_type": "campaign.delivery.webhook.received"}, "worker-1"
    ) == {"ignored": True}


def test_process_event_ignores_malformed_dispatch_ids():
    assert worker.process_dispatch_event(
        None,
        {"event_type": "campaign.dispatch.queued", "tenant_id": "bad", "dispatch_id": "bad"},
        "worker-1",
    ) == {"ignored": True, "reason": "invalid_dispatch_event"}


def test_process_queued_dispatch_sends_only_after_claim_and_releases(monkeypatch):
    tenant, dispatch_id = uuid4(), uuid4()
    row = _dispatch_row()
    claim = object()
    session = Session([row])
    calls = []
    sent = SimpleNamespace(provider_message_id="provider-message-1")

    monkeypatch.setattr(worker, "claim_queued_dispatch",
                        lambda *args, **kwargs: calls.append("claim") or claim)
    monkeypatch.setattr(worker, "send_claimed_campaign_dispatch",
                        lambda *args, **kwargs: calls.append("send") or sent)
    monkeypatch.setattr(worker, "release_dispatch_send_claim",
                        lambda *args: calls.append("release") or True)
    result = worker.process_queued_dispatch(
        session, tenant, dispatch_id, "worker-1",
        adapter_factory=lambda *_: calls.append("adapter") or object(),
    )
    assert result == {
        "status": "sent", "dispatch_id": str(dispatch_id),
        "provider_message_id": "provider-message-1",
    }
    assert calls == ["claim", "adapter", "send", "release"]


def test_process_queued_dispatch_skips_non_queued_rows(monkeypatch):
    tenant, dispatch_id = uuid4(), uuid4()
    session = Session([_dispatch_row(status="sent")])
    monkeypatch.setattr(worker, "claim_queued_dispatch",
                        lambda *a, **k: pytest.fail("must not claim progressed dispatch"))
    assert worker.process_queued_dispatch(
        session, tenant, dispatch_id, "worker-1"
    ) == {"status": "already_progressed"}


def test_process_queued_dispatch_schedules_transient_failure(monkeypatch):
    tenant, dispatch_id = uuid4(), uuid4()
    row = _dispatch_row(attempts=2)
    session = Session([row])
    claim = object()
    calls = []
    due = datetime(2026, 12, 30, 12, 10, tzinfo=timezone.utc)
    monkeypatch.setattr(worker, "claim_queued_dispatch", lambda *a, **k: claim)
    monkeypatch.setattr(worker, "send_claimed_campaign_dispatch",
                        lambda *a, **k: (_ for _ in ()).throw(
                            ResendProviderError("temporarily unavailable", "timeout")
                        ))
    monkeypatch.setattr(worker, "release_dispatch_send_claim",
                        lambda *a: calls.append("release") or True)
    monkeypatch.setattr(worker, "schedule_dispatch_retry",
                        lambda *a, **k: calls.append(("schedule", a[4], a[5])) or due)
    result = worker.process_queued_dispatch(
        session, tenant, dispatch_id, "worker-1",
        adapter_factory=lambda *_: object(),
    )
    assert result["status"] == "retry_scheduled"
    assert result["attempt_count"] == 3
    assert calls == [("schedule", 3, "timeout"), "release"]


def test_process_queued_dispatch_fails_permanently_after_retry_exhaustion(monkeypatch):
    tenant, dispatch_id = uuid4(), uuid4()
    row = _dispatch_row(attempts=5)
    session = Session([row])
    claim = object()
    monkeypatch.setattr(worker, "claim_queued_dispatch", lambda *a, **k: claim)
    monkeypatch.setattr(worker, "send_claimed_campaign_dispatch",
                        lambda *a, **k: (_ for _ in ()).throw(
                            ResendProviderError("rate limited", "rate_limited")
                        ))
    monkeypatch.setattr(worker, "release_dispatch_send_claim", lambda *a: True)
    monkeypatch.setattr(worker, "schedule_dispatch_retry",
                        lambda *a, **k: (_ for _ in ()).throw(
                            DispatchBlocked("Dispatch retry limit reached")
                        ))
    failed = []
    monkeypatch.setattr(worker, "mark_dispatch_terminal",
                        lambda *a, **k: failed.append(a))
    result = worker.process_queued_dispatch(
        session, tenant, dispatch_id, "worker-1", adapter_factory=lambda *_: object()
    )
    assert result["status"] == "failed"
    assert failed and failed[0][5] == "failed"


def test_permanent_preflight_block_marks_dispatch_suppressed_for_consent(monkeypatch):
    tenant, dispatch_id = uuid4(), uuid4()
    row = _dispatch_row()
    session = Session([row])
    claim = object()
    monkeypatch.setattr(worker, "claim_queued_dispatch", lambda *a, **k: claim)
    monkeypatch.setattr(worker, "send_claimed_campaign_dispatch",
                        lambda *a, **k: (_ for _ in ()).throw(
                            DispatchBlocked("Recipient is no longer eligible: channel consent not granted")
                        ))
    monkeypatch.setattr(worker, "release_dispatch_send_claim", lambda *a: True)
    outcomes = []
    monkeypatch.setattr(worker, "mark_dispatch_terminal",
                        lambda *a, **k: outcomes.append(a))
    result = worker.process_queued_dispatch(
        session, tenant, dispatch_id, "worker-1", adapter_factory=lambda *_: object()
    )
    assert result["status"] == "suppressed"
    assert outcomes[0][5] == "suppressed"


def test_reconciliation_errors_replay_instead_of_marking_failed(monkeypatch):
    tenant, dispatch_id = uuid4(), uuid4()
    session = Session([_dispatch_row()])
    claim = object()
    monkeypatch.setattr(worker, "claim_queued_dispatch", lambda *a, **k: claim)
    monkeypatch.setattr(worker, "send_claimed_campaign_dispatch",
                        lambda *a, **k: (_ for _ in ()).throw(
                            DispatchReconciliationError("uncertain provider acceptance")
                        ))
    monkeypatch.setattr(worker, "release_dispatch_send_claim", lambda *a: True)
    monkeypatch.setattr(worker, "mark_dispatch_terminal",
                        lambda *a, **k: pytest.fail("must replay reconciliation error"))
    with pytest.raises(DispatchReconciliationError):
        worker.process_queued_dispatch(
            session, tenant, dispatch_id, "worker-1", adapter_factory=lambda *_: object()
        )


def test_retry_worker_keeps_unclaimed_due_row_for_another_sender(monkeypatch):
    tenant, dispatch_id = uuid4(), uuid4()
    due_at = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    retry = {
        "tenant_id": tenant, "dispatch_id": dispatch_id, "campaign_id": uuid4(),
        "due_at": due_at, "attempt_count": 1, "shard": 3,
    }
    session = Session()
    calls = []
    monkeypatch.setattr(worker, "claim_due_dispatch_retries", lambda *a, **k: [retry])
    monkeypatch.setattr(worker, "process_queued_dispatch",
                        lambda *a, **k: {"status": "claim_unavailable"})
    monkeypatch.setattr(worker, "release_dispatch_retry_claim",
                        lambda *a: calls.append("release_retry") or True)
    monkeypatch.setattr(worker, "complete_dispatch_retry",
                        lambda *a, **k: pytest.fail("must not delete due retry row"))
    result = worker.process_due_retry(session, 3, "worker-1")
    assert result["status"] == "claim_unavailable"
    assert calls == ["release_retry"]


def test_retry_worker_completes_claim_after_success(monkeypatch):
    tenant, dispatch_id = uuid4(), uuid4()
    retry = {
        "tenant_id": tenant, "dispatch_id": dispatch_id, "campaign_id": uuid4(),
        "due_at": datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc),
        "attempt_count": 1, "shard": 3,
    }
    monkeypatch.setattr(worker, "claim_due_dispatch_retries", lambda *a, **k: [retry])
    monkeypatch.setattr(worker, "process_queued_dispatch",
                        lambda *a, **k: {"status": "sent"})
    completed = []
    monkeypatch.setattr(worker, "complete_dispatch_retry",
                        lambda *a, **k: completed.append(a) or True)
    result = worker.process_due_retry(Session(), 3, "worker-1")
    assert result["status"] == "sent"
    assert result["retry_claim_completed"] is True
    assert len(completed) == 1



def test_materialize_repairs_both_missing_dispatch_projections():
    tenant, campaign_id, dispatch_id, contact_id = (uuid4() for _ in range(4))
    from app.campaign_dispatch import recipient_idempotency_key
    channel = "email"
    created_at = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    event = {
        "event_type": "campaign.dispatch.queued",
        "tenant_id": str(tenant),
        "campaign_id": str(campaign_id),
        "dispatch_id": str(dispatch_id),
        "contact_id": str(contact_id),
        "channel": channel,
        "idempotency_key": recipient_idempotency_key(tenant, campaign_id, contact_id, channel),
        "created_at": created_at.isoformat(),
    }
    session = Session([
        SimpleNamespace(dispatch_id=dispatch_id),
        SimpleNamespace(channel="email"),
        None,
        None,
    ])
    assert worker.materialize_dispatch_projections(session, event) is True
    assert len(session.calls) == 5
    assert "campaign_dispatch_idempotency_by_shard" in session.calls[0][0]
    assert "campaigns_by_tenant" in session.calls[1][0]
    assert "campaign_dispatch_by_campaign" in session.calls[2][0]
    assert "campaign_dispatch_by_id" in session.calls[3][0]
    assert "campaign_delivery_analytics_by_tenant_day" in session.calls[4][0]
    assert "IF NOT EXISTS" in session.calls[2][0]
    assert "IF NOT EXISTS" in session.calls[3][0]


def test_materialize_rejects_wrong_idempotency_key_or_campaign_channel():
    tenant, campaign_id, dispatch_id, contact_id = (uuid4() for _ in range(4))
    from app.campaign_dispatch import recipient_idempotency_key
    event = {
        "event_type": "campaign.dispatch.queued",
        "tenant_id": str(tenant),
        "campaign_id": str(campaign_id),
        "dispatch_id": str(dispatch_id),
        "contact_id": str(contact_id),
        "channel": "email",
        "idempotency_key": "not-the-tenant-recipient-key",
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    session = Session([])
    assert not worker.materialize_dispatch_projections(session, event)
    assert session.calls == []

    event["idempotency_key"] = recipient_idempotency_key(
        tenant, campaign_id, contact_id, "email"
    )
    session = Session([
        SimpleNamespace(dispatch_id=dispatch_id),
        SimpleNamespace(channel="telegram"),
    ])
    assert not worker.materialize_dispatch_projections(session, event)
    assert len(session.calls) == 2


def test_queue_event_materializes_before_processing(monkeypatch):
    tenant, campaign_id, dispatch_id, contact_id = (uuid4() for _ in range(4))
    event = {
        "event_type": "campaign.dispatch.queued",
        "tenant_id": str(tenant),
        "campaign_id": str(campaign_id),
        "dispatch_id": str(dispatch_id),
        "contact_id": str(contact_id),
        "channel": "email",
        "idempotency_key": "already-validated-by-materializer",
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    calls = []
    monkeypatch.setattr(worker, "materialize_dispatch_projections",
                        lambda _session, _event: calls.append("materialize") or True)
    monkeypatch.setattr(worker, "process_queued_dispatch",
                        lambda *_args, **_kwargs: calls.append("process") or {"status": "sent"})
    result = worker.process_dispatch_event(Session([]), event, "worker-1")
    assert result == {"status": "sent"}
    assert calls == ["materialize", "process"]


def test_mark_dispatch_terminal_records_failed_outcome_analytics(monkeypatch):
    tenant, campaign_id, dispatch_id = uuid4(), uuid4(), uuid4()
    session = Session([
        SimpleNamespace(applied=True), SimpleNamespace(applied=True),
        SimpleNamespace(status="failed"), SimpleNamespace(status="failed"),
    ])
    recorded = []
    monkeypatch.setattr(
        worker, "record_campaign_delivery_event",
        lambda *args: recorded.append(args),
    )

    applied = worker.mark_dispatch_terminal(
        session, tenant, campaign_id, dispatch_id, 3, "failed",
        "provider rate limit", datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc),
        "email",
    )

    assert applied is True
    assert len(recorded) == 1
    assert recorded[0][0:6] == (
        session, tenant, campaign_id, dispatch_id, "email", "failed",
    )
    assert recorded[0][-1] == "provider rate limit"


def test_mark_dispatch_terminal_does_not_record_when_authoritative_lwt_loses(monkeypatch):
    tenant, campaign_id, dispatch_id = uuid4(), uuid4(), uuid4()
    session = Session([
        SimpleNamespace(applied=False), SimpleNamespace(applied=True),
        SimpleNamespace(status="queued"), SimpleNamespace(status="suppressed"),
    ])
    monkeypatch.setattr(
        worker, "record_campaign_delivery_event",
        lambda *args: pytest.fail("must not record a transition that did not apply"),
    )

    applied = worker.mark_dispatch_terminal(
        session, tenant, campaign_id, dispatch_id, 1, "suppressed",
        "consent withdrawn", channel="whatsapp",
    )

    assert applied is False



def test_mark_dispatch_terminal_repairs_partial_projection_on_retry(monkeypatch):
    tenant, campaign_id, dispatch_id = uuid4(), uuid4(), uuid4()
    # First call commits the by-id row but loses the campaign projection LWT.
    # The second call must finish the remaining queued projection and only then
    # report success / emit analytics.
    session = Session([
        SimpleNamespace(applied=True), SimpleNamespace(applied=False),
        SimpleNamespace(status="failed"), SimpleNamespace(status="queued"),
        SimpleNamespace(applied=False), SimpleNamespace(applied=True),
        SimpleNamespace(status="failed"), SimpleNamespace(status="failed"),
    ])
    recorded = []
    monkeypatch.setattr(
        worker, "record_campaign_delivery_event",
        lambda *args: recorded.append(args),
    )

    first = worker.mark_dispatch_terminal(
        session, tenant, campaign_id, dispatch_id, 2, "failed",
        "provider rejected request", channel="email",
    )
    second = worker.mark_dispatch_terminal(
        session, tenant, campaign_id, dispatch_id, 2, "failed",
        "provider rejected request", channel="email",
    )

    assert first is False
    assert second is True
    assert len(recorded) == 1
    assert len(session.calls) == 8
