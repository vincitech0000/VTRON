from datetime import datetime, timezone
from types import SimpleNamespace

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


def test_process_event_only_applies_verified_webhook_envelopes(monkeypatch):
    seen = []
    monkeypatch.setattr(
        campaign_delivery_worker,
        "apply_verified_delivery_event",
        lambda _session, event: seen.append(event) or {"applied": True},
    )
    webhook = {"event_type": "campaign.delivery.webhook.received"}
    assert campaign_delivery_worker.process_event(None, webhook) == {"applied": True}
    assert seen == [webhook]
    assert campaign_delivery_worker.process_event(None, {"event_type": "campaign.dispatch.queued"}) == {"ignored": True}
