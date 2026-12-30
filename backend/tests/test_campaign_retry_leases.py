from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

from app.campaign_dispatch import (
    claim_due_dispatch_retries,
    complete_dispatch_retry,
    release_dispatch_retry_claim,
    renew_dispatch_retry_claim,
)


class Result:
    def __init__(self, row=None, applied=False):
        self.row = row
        self.applied = applied

    def one(self):
        return self.row if self.row is not None else SimpleNamespace(applied=self.applied)


class LeaseSession:
    def __init__(self, due_rows, claim_results, claim_row=None):
        self.due_rows = due_rows
        self.claim_results = iter(claim_results)
        self.claim_row = claim_row
        self.calls = []

    def execute(self, query, params=None):
        self.calls.append((query, params))
        if query.startswith("SELECT due_at"):
            return self.due_rows
        if query.startswith("INSERT INTO campaign_dispatch_retry_claims"):
            return Result(applied=next(self.claim_results))
        if query.startswith("SELECT worker_id"):
            return Result(self.claim_row or SimpleNamespace(worker_id="old-worker", lease_until=datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=60)))
        if query.startswith("UPDATE campaign_dispatch_retry_claims"):
            return Result(applied=next(self.claim_results))
        if query.startswith("DELETE"):
            return Result(applied=next(self.claim_results))
        return Result()


def _due_row(now):
    return SimpleNamespace(
        due_at=now - timedelta(seconds=1), tenant_id=uuid4(), campaign_id=uuid4(),
        dispatch_id=uuid4(), attempt_count=2, error_code="timeout",
    )


def test_claim_due_retry_uses_conditional_insert_and_returns_lease():
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    row = _due_row(now)
    session = LeaseSession([row], [True])
    claims = claim_due_dispatch_retries(session, 4, "worker-a", now)
    assert len(claims) == 1
    assert claims[0]["worker_id"] == "worker-a"
    assert claims[0]["lease_until"] == now + timedelta(seconds=90)
    assert "IF NOT EXISTS" in session.calls[1][0]


def test_active_retry_lease_is_not_stolen():
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    row = _due_row(now)
    session = LeaseSession([row], [False])
    claims = claim_due_dispatch_retries(session, 4, "worker-b", now)
    assert claims == []
    assert len(session.calls) == 3
    assert not any(call[0].startswith("UPDATE") for call in session.calls)


def test_expired_retry_lease_uses_compare_and_set_takeover():
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    row = _due_row(now)
    session = LeaseSession(
        [row], [False, True],
        SimpleNamespace(worker_id="old-worker", lease_until=now - timedelta(seconds=1)),
    )
    claims = claim_due_dispatch_retries(session, 4, "worker-b", now)
    assert len(claims) == 1
    assert any("IF lease_until=%s" in query for query, _ in session.calls)


def test_release_requires_current_worker_ownership():
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    session = LeaseSession([], [True])
    assert release_dispatch_retry_claim(session, 4, now, uuid4(), uuid4(), "worker-a") is True
    assert "IF worker_id=%s" in session.calls[0][0]


def test_complete_retry_renews_owned_claim_before_deleting_retry_row():
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    tenant, dispatch = uuid4(), uuid4()
    session = LeaseSession(
        [], [True, True, True],
        SimpleNamespace(worker_id="worker-a", lease_until=now + timedelta(seconds=30)),
    )
    assert complete_dispatch_retry(session, 4, now, tenant, dispatch, "worker-a", now) is True
    assert session.calls[1][0].startswith("UPDATE campaign_dispatch_retry_claims")
    assert session.calls[2][0].startswith("DELETE FROM campaign_dispatch_retry_by_shard")
    assert session.calls[3][0].startswith("DELETE FROM campaign_dispatch_retry_claims")


def test_complete_retry_rejects_an_expired_or_foreign_lease():
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    session = LeaseSession(
        [], [],
        SimpleNamespace(worker_id="other-worker", lease_until=now + timedelta(seconds=30)),
    )
    assert complete_dispatch_retry(session, 4, now, uuid4(), uuid4(), "worker-a", now) is False
    assert len(session.calls) == 1


def test_renew_retry_claim_requires_live_lease_owner():
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    session = LeaseSession(
        [], [True],
        SimpleNamespace(worker_id="worker-a", lease_until=now + timedelta(seconds=10)),
    )
    assert renew_dispatch_retry_claim(
        session, 4, now, uuid4(), uuid4(), "worker-a", now, lease_seconds=120
    ) is True
    assert "IF worker_id=%s AND lease_until=%s" in session.calls[1][0]


def test_renew_retry_claim_rejects_foreign_worker():
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    session = LeaseSession(
        [], [],
        SimpleNamespace(worker_id="worker-b", lease_until=now + timedelta(seconds=10)),
    )
    assert renew_dispatch_retry_claim(
        session, 4, now, uuid4(), uuid4(), "worker-a", now
    ) is False
    assert len(session.calls) == 1


def test_claim_reclaims_expired_naive_cassandra_timestamp():
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    row = _due_row(now)
    naive_expiry = (now - timedelta(seconds=5)).replace(tzinfo=None)
    session = LeaseSession(
        [row], [False, True],
        SimpleNamespace(worker_id="old-worker", lease_until=naive_expiry),
    )
    claims = claim_due_dispatch_retries(session, 4, "worker-b", now)
    assert len(claims) == 1
