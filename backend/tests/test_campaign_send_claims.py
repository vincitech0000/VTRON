from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

from app.campaign_send_claims import (
    claim_queued_dispatch,
    dispatch_send_shard,
    release_dispatch_send_claim,
    renew_dispatch_send_claim,
    verify_dispatch_send_claim,
)


class Session:
    def __init__(self, rows):
        self.rows = iter(rows)
        self.calls = []

    def execute(self, query, params=None):
        self.calls.append((query, params))
        return SimpleNamespace(one=lambda: next(self.rows, None))


def _claim(now=None):
    now = now or datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    tenant_id, dispatch_id = uuid4(), uuid4()
    session = Session([
        SimpleNamespace(campaign_id=uuid4(), status="queued"),
        SimpleNamespace(applied=True),
    ])
    claim = claim_queued_dispatch(
        session, tenant_id, dispatch_id, "sender-1", now=now
    )
    return now, session, claim


def test_send_shard_is_stable_and_tenant_scoped():
    # Fixed UUIDs guarantee distinct expected shards rather than relying on
    # two random tenant IDs not colliding in a 64-shard hash space.
    tenant, other_tenant, dispatch = UUID(int=1), UUID(int=101), UUID(int=2)
    assert dispatch_send_shard(tenant, dispatch) == dispatch_send_shard(tenant, dispatch)
    assert 0 <= dispatch_send_shard(tenant, dispatch) < 64
    assert dispatch_send_shard(tenant, dispatch) == 38
    assert dispatch_send_shard(other_tenant, dispatch) == 45
    assert dispatch_send_shard(tenant, dispatch) != dispatch_send_shard(other_tenant, dispatch)


def test_first_worker_claims_only_a_queued_tenant_dispatch():
    now, session, claim = _claim()
    assert claim is not None
    assert claim.worker_id == "sender-1"
    assert claim.lease_until == now + timedelta(seconds=90)
    assert len(session.calls) == 2
    assert "tenant_id=%s AND dispatch_id=%s" in session.calls[0][0]
    assert "IF NOT EXISTS" in session.calls[1][0]
    assert session.calls[1][1][1] == claim.tenant_id
    assert session.calls[1][1][2] == claim.dispatch_id


def test_non_queued_dispatch_is_not_claimed():
    session = Session([SimpleNamespace(campaign_id=uuid4(), status="sending")])
    assert claim_queued_dispatch(session, uuid4(), uuid4(), "sender-1") is None
    assert len(session.calls) == 1


def test_live_claim_cannot_be_stolen_by_another_worker():
    now = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    tenant, dispatch = uuid4(), uuid4()
    session = Session([
        SimpleNamespace(campaign_id=uuid4(), status="queued"),
        SimpleNamespace(applied=False),
        SimpleNamespace(worker_id="sender-1", lease_token=uuid4(),
                        lease_until=now + timedelta(seconds=30)),
    ])
    assert claim_queued_dispatch(session, tenant, dispatch, "sender-2", now=now) is None
    assert len(session.calls) == 3


def test_expired_claim_is_taken_over_with_compare_and_set():
    now = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    tenant, dispatch, old_token = uuid4(), uuid4(), uuid4()
    old_until = now - timedelta(seconds=1)
    session = Session([
        SimpleNamespace(campaign_id=uuid4(), status="queued"),
        SimpleNamespace(applied=False),
        SimpleNamespace(worker_id="sender-old", lease_token=old_token, lease_until=old_until),
        SimpleNamespace(applied=True),
    ])
    claim = claim_queued_dispatch(session, tenant, dispatch, "sender-new", now=now)
    assert claim is not None
    assert claim.worker_id == "sender-new"
    assert claim.lease_token != old_token
    takeover_query, params = session.calls[3]
    assert "IF worker_id=%s AND lease_token=%s AND lease_until=%s" in takeover_query
    assert params[-3:] == ("sender-old", old_token, old_until)


def test_expired_claim_takeover_loses_cleanly_when_cas_fails():
    now = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    session = Session([
        SimpleNamespace(campaign_id=uuid4(), status="queued"),
        SimpleNamespace(applied=False),
        SimpleNamespace(worker_id="sender-old", lease_token=uuid4(),
                        lease_until=now - timedelta(seconds=1)),
        SimpleNamespace(applied=False),
    ])
    assert claim_queued_dispatch(session, uuid4(), uuid4(), "sender-new", now=now) is None


def test_verify_requires_matching_live_worker_token_and_expiry():
    now, _, claim = _claim()
    live = Session([SimpleNamespace(
        worker_id=claim.worker_id, lease_token=claim.lease_token,
        lease_until=claim.lease_until,
    )])
    assert verify_dispatch_send_claim(live, claim, now=now)
    stale = Session([SimpleNamespace(
        worker_id=claim.worker_id, lease_token=uuid4(),
        lease_until=claim.lease_until,
    )])
    assert not verify_dispatch_send_claim(stale, claim, now=now)
    expired = Session([SimpleNamespace(
        worker_id=claim.worker_id, lease_token=claim.lease_token,
        lease_until=now,
    )])
    assert not verify_dispatch_send_claim(expired, claim, now=now)


def test_renew_requires_live_ownership_and_uses_token_cas():
    now, _, claim = _claim()
    session = Session([
        SimpleNamespace(worker_id=claim.worker_id, lease_token=claim.lease_token,
                        lease_until=claim.lease_until),
        SimpleNamespace(applied=True),
    ])
    assert renew_dispatch_send_claim(session, claim, now=now, lease_seconds=120)
    query, params = session.calls[1]
    assert "IF worker_id=%s AND lease_token=%s AND lease_until=%s" in query
    assert params[-3:] == (claim.worker_id, claim.lease_token, claim.lease_until)


def test_expired_or_replaced_claim_cannot_be_renewed():
    now, _, claim = _claim()
    session = Session([SimpleNamespace(
        worker_id=claim.worker_id, lease_token=uuid4(), lease_until=claim.lease_until,
    )])
    assert not renew_dispatch_send_claim(session, claim, now=now)


def test_release_is_conditional_on_worker_and_unique_token():
    _, _, claim = _claim()
    session = Session([SimpleNamespace(applied=False)])
    assert not release_dispatch_send_claim(session, claim)
    query, params = session.calls[0]
    assert "IF worker_id=%s AND lease_token=%s" in query
    assert params[-2:] == (claim.worker_id, claim.lease_token)
