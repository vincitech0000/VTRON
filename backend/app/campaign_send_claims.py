"""Lease-backed claims for ordinary queued campaign dispatches.

This is a coordination primitive only. A worker must still run the complete
sender preflight and require a provider adapter with provider-side idempotency
before attempting any external send.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

from .campaign_dispatch import DispatchBlocked, IDEMPOTENCY_SHARDS


DEFAULT_SEND_LEASE_SECONDS = 90
MIN_SEND_LEASE_SECONDS = 5
MAX_SEND_LEASE_SECONDS = 900


@dataclass(frozen=True)
class DispatchSendClaim:
    shard: int
    tenant_id: UUID
    dispatch_id: UUID
    worker_id: str
    lease_token: UUID
    lease_until: datetime
    claimed_at: datetime


def dispatch_send_shard(
    tenant_id: UUID,
    dispatch_id: UUID,
    shard_count: int = IDEMPOTENCY_SHARDS,
) -> int:
    """Return a stable shard for a tenant-owned dispatch claim."""
    if shard_count < 1:
        raise ValueError("shard_count must be positive")
    raw = f"{tenant_id}:{dispatch_id}:send".encode("utf-8")
    import hashlib

    return int(hashlib.sha256(raw).hexdigest()[:8], 16) % shard_count


def _send_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _validate_send_lease(worker_id: str, lease_seconds: int) -> None:
    if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 160:
        raise ValueError("worker_id must be between 1 and 160 characters")
    if lease_seconds < MIN_SEND_LEASE_SECONDS or lease_seconds > MAX_SEND_LEASE_SECONDS:
        raise ValueError("lease_seconds must be between 5 and 900")


def claim_queued_dispatch(
    session: Any,
    tenant_id: UUID,
    dispatch_id: UUID,
    worker_id: str,
    now: datetime | None = None,
    lease_seconds: int = DEFAULT_SEND_LEASE_SECONDS,
) -> DispatchSendClaim | None:
    """Acquire a queued dispatch lease, or take over only an expired lease.

    A caller receiving None must not send. After a successful claim, the caller
    must run prepare_campaign_dispatch_attempt() again before provider work.
    """
    _validate_send_lease(worker_id, lease_seconds)
    dispatch = session.execute(
        "SELECT campaign_id,status FROM campaign_dispatch_by_id "
        "WHERE tenant_id=%s AND dispatch_id=%s",
        (tenant_id, dispatch_id),
    ).one()
    if not dispatch or str(dispatch.status or "").casefold() != "queued":
        return None

    current_time = _send_utc(now or datetime.now(timezone.utc))
    lease_until = current_time + timedelta(seconds=lease_seconds)
    shard = dispatch_send_shard(tenant_id, dispatch_id)
    lease_token = uuid4()
    key = (shard, tenant_id, dispatch_id)

    inserted = session.execute(
        "INSERT INTO campaign_dispatch_send_claims_by_shard "
        "(shard,tenant_id,dispatch_id,worker_id,lease_token,lease_until,claimed_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
        (*key, worker_id, lease_token, lease_until, current_time),
    ).one()
    if bool(getattr(inserted, "applied", False)):
        return DispatchSendClaim(
            shard, tenant_id, dispatch_id, worker_id, lease_token, lease_until, current_time
        )

    existing = session.execute(
        "SELECT worker_id,lease_token,lease_until "
        "FROM campaign_dispatch_send_claims_by_shard "
        "WHERE shard=%s AND tenant_id=%s AND dispatch_id=%s",
        key,
    ).one()
    if (
        not existing
        or not existing.worker_id
        or not existing.lease_token
        or not existing.lease_until
        or _send_utc(existing.lease_until) > current_time
    ):
        return None

    takeover = session.execute(
        "UPDATE campaign_dispatch_send_claims_by_shard "
        "SET worker_id=%s,lease_token=%s,lease_until=%s,claimed_at=%s "
        "WHERE shard=%s AND tenant_id=%s AND dispatch_id=%s "
        "IF worker_id=%s AND lease_token=%s AND lease_until=%s",
        (
            worker_id, lease_token, lease_until, current_time, *key,
            existing.worker_id, existing.lease_token, existing.lease_until,
        ),
    ).one()
    if not bool(getattr(takeover, "applied", False)):
        return None
    return DispatchSendClaim(
        shard, tenant_id, dispatch_id, worker_id, lease_token, lease_until, current_time
    )


def verify_dispatch_send_claim(
    session: Any,
    claim: DispatchSendClaim,
    now: datetime | None = None,
) -> bool:
    """Check live ownership immediately before a provider operation."""
    current_time = _send_utc(now or datetime.now(timezone.utc))
    row = session.execute(
        "SELECT worker_id,lease_token,lease_until "
        "FROM campaign_dispatch_send_claims_by_shard "
        "WHERE shard=%s AND tenant_id=%s AND dispatch_id=%s",
        (claim.shard, claim.tenant_id, claim.dispatch_id),
    ).one()
    return bool(
        row
        and row.worker_id == claim.worker_id
        and row.lease_token == claim.lease_token
        and row.lease_until
        and _send_utc(row.lease_until) > current_time
    )


def renew_dispatch_send_claim(
    session: Any,
    claim: DispatchSendClaim,
    now: datetime | None = None,
    lease_seconds: int = DEFAULT_SEND_LEASE_SECONDS,
) -> bool:
    """Renew only a live claim whose worker and unique token still match."""
    _validate_send_lease(claim.worker_id, lease_seconds)
    current_time = _send_utc(now or datetime.now(timezone.utc))
    key = (claim.shard, claim.tenant_id, claim.dispatch_id)
    existing = session.execute(
        "SELECT worker_id,lease_token,lease_until "
        "FROM campaign_dispatch_send_claims_by_shard "
        "WHERE shard=%s AND tenant_id=%s AND dispatch_id=%s",
        key,
    ).one()
    if (
        not existing
        or existing.worker_id != claim.worker_id
        or existing.lease_token != claim.lease_token
        or not existing.lease_until
        or _send_utc(existing.lease_until) <= current_time
    ):
        return False

    renewed_until = current_time + timedelta(seconds=lease_seconds)
    result = session.execute(
        "UPDATE campaign_dispatch_send_claims_by_shard SET lease_until=%s "
        "WHERE shard=%s AND tenant_id=%s AND dispatch_id=%s "
        "IF worker_id=%s AND lease_token=%s AND lease_until=%s",
        (renewed_until, *key, claim.worker_id, claim.lease_token, existing.lease_until),
    ).one()
    return bool(getattr(result, "applied", False))


def release_dispatch_send_claim(
    session: Any,
    claim: DispatchSendClaim,
) -> bool:
    """Release only this exact lease; stale workers cannot clear a takeover."""
    result = session.execute(
        "DELETE FROM campaign_dispatch_send_claims_by_shard "
        "WHERE shard=%s AND tenant_id=%s AND dispatch_id=%s "
        "IF worker_id=%s AND lease_token=%s",
        (
            claim.shard, claim.tenant_id, claim.dispatch_id,
            claim.worker_id, claim.lease_token,
        ),
    ).one()
    return bool(getattr(result, "applied", False))
