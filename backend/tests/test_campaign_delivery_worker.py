from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

from app import campaign_delivery_worker


class FakeSession:
    def __init__(self, rows):
        self.rows = iter(rows)
        self.calls = []

    def execute(self, query, params=None):
        self.calls.append((query, params))
        return SimpleNamespace(__iter__=lambda self: iter([]))


class FakeProducer:
    def __init__(self):
        self.sent = []

    def send(self, topic, key, value):
        self.sent.append((topic, key, value))
        return SimpleNamespace(get=lambda timeout: None)


def test_relay_publishes_then_deletes_outbox_rows(monkeypatch):
    class Rows:
        def __iter__(self):
            return iter([SimpleNamespace(
                shard=0,
                created_at=datetime.now(timezone.utc),
                event_id="event-1",
                payload_json='{"event_type":"campaign.delivery.webhook.received"}',
            )])

    class Session:
        def __init__(self):
            self.calls = []

        def execute(self, query, params=None):
            self.calls.append((query, params))
            if query.startswith("SELECT"):
                if params[0] == 0:
                    return Rows()
                return []
            return None

    session = Session()
    producer = FakeProducer()
    count = campaign_delivery_worker.relay_outbox_once(session, producer, limit=10)
    assert count == 1
    assert len(producer.sent) == 1
    assert producer.sent[0][0] == campaign_delivery_worker.TOPIC
    assert any(call[0].startswith("DELETE") for call in session.calls)


def test_process_event_claims_before_applying_verified_webhook(monkeypatch):
    seen = []
    tenant, dispatch = uuid4(), uuid4()
    claim = object()
    monkeypatch.setattr(
        campaign_delivery_worker,
        "prepare_delivery_event_processing_record",
        lambda _session, event: {
            "tenant_id": tenant, "dispatch_id": dispatch,
            "provider_event_id": "event-1", "processed": False,
        },
    )
    monkeypatch.setattr(
        campaign_delivery_worker,
        "claim_delivery_event_processing",
        lambda *args: claim,
    )
    monkeypatch.setattr(
        campaign_delivery_worker,
        "apply_verified_delivery_event",
        lambda _session, event, claim=None: seen.append((event, claim)) or {"applied": True},
    )
    webhook = {"event_type": "campaign.delivery.webhook.received"}
    assert campaign_delivery_worker.process_event(None, webhook, "worker-a") == {"applied": True}
    assert seen == [(webhook, claim)]
    assert campaign_delivery_worker.process_event(None, {"event_type": "campaign.dispatch.queued"}) == {"ignored": True}


def test_process_event_defers_when_another_worker_owns_callback(monkeypatch):
    tenant, dispatch = uuid4(), uuid4()
    monkeypatch.setattr(
        campaign_delivery_worker,
        "prepare_delivery_event_processing_record",
        lambda *_: {
            "tenant_id": tenant, "dispatch_id": dispatch,
            "provider_event_id": "event-1", "processed": False,
        },
    )
    monkeypatch.setattr(
        campaign_delivery_worker,
        "claim_delivery_event_processing",
        lambda *args: None,
    )
    monkeypatch.setattr(
        campaign_delivery_worker,
        "apply_verified_delivery_event",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not apply")),
    )
    result = campaign_delivery_worker.process_event(
        None, {"event_type": "campaign.delivery.webhook.received"}, "worker-b"
    )
    assert result["busy"] is True


def test_process_event_records_failure_and_defers_callback(monkeypatch):
    tenant, dispatch = uuid4(), uuid4()
    claim = SimpleNamespace(
        provider_event_id="event-1", attempts=2,
    )
    retry_at = datetime(2026, 12, 30, 12, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(
        campaign_delivery_worker,
        "prepare_delivery_event_processing_record",
        lambda *_: {
            "tenant_id": tenant, "dispatch_id": dispatch,
            "provider_event_id": "event-1", "processed": False,
        },
    )
    monkeypatch.setattr(
        campaign_delivery_worker,
        "claim_delivery_event_processing",
        lambda *args: claim,
    )
    monkeypatch.setattr(
        campaign_delivery_worker,
        "apply_verified_delivery_event",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("projection failed")),
    )
    deferred = []
    monkeypatch.setattr(
        campaign_delivery_worker, "defer_delivery_event_claim",
        lambda _session, actual, error: deferred.append((actual, error))
        or SimpleNamespace(retry_at=retry_at, terminal=False),
    )
    result = campaign_delivery_worker.process_event(
        None, {"event_type": "campaign.delivery.webhook.received"}, "worker-a"
    )
    assert result["busy"] is True
    assert result["retry_at"] == retry_at.isoformat()
    assert deferred == [(claim, "projection failed")]


def test_process_event_ignores_verified_callback_without_vytron_mapping(monkeypatch):
    monkeypatch.setattr(
        campaign_delivery_worker,
        "prepare_delivery_event_processing_record",
        lambda *_: {
            "tenant_id": uuid4(),
            "dispatch_id": None,
            "provider_event_id": "event-external",
            "processed": True,
            "unmatched": True,
        },
    )
    monkeypatch.setattr(
        campaign_delivery_worker, "claim_delivery_event_processing",
        lambda *args: (_ for _ in ()).throw(AssertionError("must not claim an unmatched event")),
    )
    result = campaign_delivery_worker.process_event(
        None,
        {"event_type": "campaign.delivery.webhook.received", "provider": "resend"},
        "worker-a",
    )
    assert result == {
        "ignored": True, "reason": "unmatched_provider_message"
    }


def test_process_event_stops_retrying_after_terminal_failure(monkeypatch):
    tenant, dispatch = uuid4(), uuid4()
    claim = SimpleNamespace(provider_event_id="terminal-event", attempts=10)
    terminal_result = SimpleNamespace(retry_at=None, terminal=True)
    monkeypatch.setattr(
        campaign_delivery_worker,
        "prepare_delivery_event_processing_record",
        lambda *_: {
            "tenant_id": tenant, "dispatch_id": dispatch,
            "provider_event_id": "terminal-event", "processed": False,
        },
    )
    monkeypatch.setattr(
        campaign_delivery_worker, "claim_delivery_event_processing",
        lambda *args: claim,
    )
    monkeypatch.setattr(
        campaign_delivery_worker, "apply_verified_delivery_event",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("still failing")),
    )
    monkeypatch.setattr(
        campaign_delivery_worker, "defer_delivery_event_claim",
        lambda *_: terminal_result,
    )
    result = campaign_delivery_worker.process_event(
        None, {"event_type": "campaign.delivery.webhook.received"}, "worker-a"
    )
    assert result["terminal"] is True
    assert "busy" not in result
