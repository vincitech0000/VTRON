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
