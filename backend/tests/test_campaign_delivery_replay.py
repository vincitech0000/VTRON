from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID, uuid1, uuid4

from app import campaign_dispatch, campaign_delivery_worker


class Result:
    def __init__(self, row=None):
        self.row = row

    def one(self):
        return self.row


class Session:
    def __init__(self, rows=()):
        self.rows = iter(rows)
        self.calls = []

    def execute(self, query, params=None):
        self.calls.append((query, params))
        return Result(next(self.rows, None))


def _payload(tenant_id, provider_event_id):
    return {
        "event_type": "campaign.delivery.webhook.received",
        "tenant_id": str(tenant_id),
        "provider": "resend",
        "provider_event_id": provider_event_id,
        "provider_message_id": "message-123",
        "delivery_event_type": "email.delivered",
        "occurred_at": datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc).isoformat(),
        "received_at": datetime(2026, 12, 30, 12, 1, tzinfo=timezone.utc).isoformat(),
        "raw_payload": {"data": {"id": "message-123"}},
    }


def test_enqueue_delivery_replay_persists_verified_payload_and_owner_history():
    tenant, campaign, dispatch, actor = uuid4(), uuid4(), uuid4(), uuid4()
    payload = _payload(tenant, "svix-event-1")
    session = Session([SimpleNamespace(applied=True), SimpleNamespace(applied=True)])
    replay_id = campaign_dispatch.enqueue_delivery_event_replay(
        session, tenant, campaign, dispatch, "svix-event-1", payload, actor,
        "Investigate callback projection", now=datetime(2026, 12, 30, 12, 2, tzinfo=timezone.utc),
    )
    assert replay_id.version == 1
    queue_query, queue_params = session.calls[0]
    assert "campaign_delivery_replay_requests_by_shard" in queue_query
    assert "IF NOT EXISTS" in queue_query
    assert queue_params[1] == replay_id
    assert queue_params[2:6] == (tenant, campaign, dispatch, "svix-event-1")
    assert "message-123" in queue_params[6]
    history_query, history_params = session.calls[1]
    assert "campaign_delivery_replay_history_by_dispatch" in history_query
    assert history_params[:4] == (tenant, dispatch, replay_id, "svix-event-1")


def test_claim_delivery_replay_request_uses_expired_lease_compare_and_set():
    tenant, campaign, dispatch, actor = uuid4(), uuid4(), uuid4(), uuid4()
    now = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    old_token = UUID(int=0)
    replay_id = uuid1()
    row = SimpleNamespace(
        tenant_id=tenant,
        campaign_id=campaign,
        dispatch_id=dispatch,
        provider_event_id="event-1",
        payload_json='{"event_type":"campaign.delivery.webhook.received"}',
        requested_by=actor,
        reason="operator retry",
        requested_at=now - timedelta(minutes=1),
        worker_id=None,
        lease_token=old_token,
        lease_until=now - timedelta(seconds=1),
        attempts=2,
    )
    session = Session([row, SimpleNamespace(applied=True)])
    claim = campaign_dispatch.claim_delivery_replay_request(
        session, 7, replay_id, "worker-b", now=now
    )
    assert claim is not None
    assert claim.attempts == 3
    assert claim.lease_token != old_token
    update_query, update_params = session.calls[1]
    assert "IF lease_token=%s AND lease_until=%s" in update_query
    assert update_params[-2:] == (old_token, row.lease_until)


def test_reopen_terminal_event_is_compare_and_set_and_increments_replay_count():
    tenant, dispatch, actor = uuid4(), uuid4(), uuid4()
    now = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    claim = SimpleNamespace(
        tenant_id=tenant, dispatch_id=dispatch, provider_event_id="event-1",
        lease_token=uuid4(), requested_by=actor, replay_id=uuid1(),
    )
    session = Session([
        SimpleNamespace(processed=False, terminal=True, replay_count=3),
        SimpleNamespace(applied=True),
    ])
    assert campaign_dispatch.reopen_terminal_delivery_event_for_replay(
        session, claim, now=now
    )
    query, params = session.calls[1]
    assert "IF processed=%s AND terminal=%s" in query
    assert params[2] == 4
    assert params[4:] == (tenant, dispatch, "event-1", False, True)


def test_replay_completion_records_outcome_before_conditional_queue_delete():
    tenant, dispatch, actor = uuid4(), uuid4(), uuid4()
    replay_id = uuid1()
    claim = SimpleNamespace(
        tenant_id=tenant, dispatch_id=dispatch, replay_id=replay_id,
        shard=2, lease_token=uuid4(), provider_event_id="event-1",
        requested_by=actor, reason="owner request",
        requested_at=datetime(2026, 12, 30, 12, 1, tzinfo=timezone.utc),
    )
    session = Session([
        SimpleNamespace(applied=True),
        None,
        SimpleNamespace(applied=True),
    ])
    assert campaign_dispatch.complete_delivery_replay_claim(
        session, claim, "applied", now=datetime(2026, 12, 30, 12, 5, tzinfo=timezone.utc)
    )
    assert "INSERT INTO campaign_delivery_replay_history_by_dispatch" in session.calls[0][0]
    assert "UPDATE campaign_delivery_replay_history_by_dispatch" in session.calls[1][0]
    assert "DELETE FROM campaign_delivery_replay_requests_by_shard" in session.calls[2][0]
    assert "IF lease_token=%s" in session.calls[2][0]


def test_worker_drains_replay_payload_without_rewinding_kafka(monkeypatch):
    tenant, campaign, dispatch, actor = uuid4(), uuid4(), uuid4(), uuid4()
    replay_id = uuid1()
    payload = _payload(tenant, "event-1")
    claim = SimpleNamespace(
        shard=0, replay_id=replay_id, tenant_id=tenant, campaign_id=campaign,
        dispatch_id=dispatch, provider_event_id="event-1",
        payload_json=__import__("json").dumps(payload), requested_by=actor,
        reason="manual review",
        requested_at=datetime(2026, 12, 30, 12, 1, tzinfo=timezone.utc),
        worker_id="worker-a", lease_token=uuid4(),
        lease_until=datetime.now(timezone.utc) + timedelta(seconds=60), attempts=1,
    )

    class QueueSession:
        def execute(self, query, params=None):
            if query.startswith("SELECT shard,replay_id FROM campaign_delivery_replay_requests_by_shard"):
                return [SimpleNamespace(replay_id=replay_id)] if params[0] == 0 else []
            if query.startswith("SELECT processed,terminal FROM campaign_delivery_event_processing_by_dispatch"):
                return Result(SimpleNamespace(processed=False, terminal=True))
            raise AssertionError("unexpected query: " + query)

    monkeypatch.setattr(
        campaign_delivery_worker, "claim_delivery_replay_request",
        lambda *args, **kwargs: claim,
    )
    monkeypatch.setattr(
        campaign_delivery_worker, "reopen_terminal_delivery_event_for_replay",
        lambda *_args, **_kwargs: True,
    )
    seen = []
    monkeypatch.setattr(
        campaign_delivery_worker, "process_event",
        lambda _session, event, worker: seen.append((event, worker)) or {"applied": True},
    )
    finished = []
    monkeypatch.setattr(
        campaign_delivery_worker, "complete_delivery_replay_claim",
        lambda _session, actual, outcome, error=None: finished.append((actual, outcome)) or True,
    )

    count = campaign_delivery_worker.drain_delivery_replays_once(
        QueueSession(), "worker-a", limit=5
    )
    assert count == 1
    assert seen == [(payload, "worker-a")]
    assert finished == [(claim, "applied")]
