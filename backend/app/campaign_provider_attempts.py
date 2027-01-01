"""Durable per-dispatch provider send attempt journal.

Attempt rows are append-once by attempt number. The journal records the
boundary before an external call and its result afterwards. A crash or timeout
after submission is explicitly marked unknown and must not be blindly retried
for providers without a server-enforced idempotency contract.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from .campaign_dispatch import DispatchBlocked


@dataclass(frozen=True)
class DispatchAttempt:
    tenant_id: UUID
    dispatch_id: UUID
    attempt_number: int
    provider: str
    idempotency_key: str
    started_at: datetime


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def begin_provider_send_attempt(
    session: Any, tenant_id: UUID, dispatch_id: UUID, attempt_number: int,
    provider: str, idempotency_key: str, now: datetime | None = None,
) -> DispatchAttempt:
    if attempt_number < 1 or not provider.strip() or not idempotency_key.strip():
        raise DispatchBlocked("Provider send attempt metadata is invalid")
    started = _utc(now or datetime.now(timezone.utc))
    result = session.execute(
        "INSERT INTO campaign_dispatch_attempts_by_dispatch "
        "(tenant_id,dispatch_id,attempt_number,provider,idempotency_key,state,started_at,finished_at,"
        "provider_message_id,error_code) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
        (tenant_id, dispatch_id, attempt_number, provider, idempotency_key,
         "started", started, None, None, None),
    ).one()
    if not bool(getattr(result, "applied", False)):
        existing = session.execute(
            "SELECT provider,idempotency_key,state,started_at FROM campaign_dispatch_attempts_by_dispatch "
            "WHERE tenant_id=%s AND dispatch_id=%s AND attempt_number=%s",
            (tenant_id, dispatch_id, attempt_number),
        ).one()
        if not existing or existing.provider != provider or existing.idempotency_key != idempotency_key:
            raise DispatchBlocked("Conflicting durable provider attempt already exists")
        if str(existing.state or "").casefold() in {"started", "unknown"}:
            raise DispatchBlocked("Previous provider attempt has an unknown outcome; reconciliation required")
        raise DispatchBlocked("Provider attempt number has already been completed")
    return DispatchAttempt(tenant_id, dispatch_id, attempt_number, provider, idempotency_key, started)


def finish_provider_send_attempt(
    session: Any, attempt: DispatchAttempt, state: str, *,
    provider_message_id: str | None = None, error_code: str | None = None,
    now: datetime | None = None,
) -> bool:
    if state not in {"accepted", "rejected", "retryable_error", "unknown"}:
        raise ValueError("Invalid provider attempt terminal state")
    finished = _utc(now or datetime.now(timezone.utc))
    result = session.execute(
        "UPDATE campaign_dispatch_attempts_by_dispatch SET state=%s,finished_at=%s,"
        "provider_message_id=%s,error_code=%s WHERE tenant_id=%s AND dispatch_id=%s "
        "AND attempt_number=%s IF state=%s",
        (state, finished, provider_message_id, (error_code or "")[:200],
         attempt.tenant_id, attempt.dispatch_id, attempt.attempt_number, "started"),
    ).one()
    if bool(getattr(result, "applied", False)):
        return True
    # A verified provider callback may win the race with the sender's HTTP
    # response. Treat the same accepted WAMID as an idempotent completion.
    existing = session.execute(
        "SELECT state,provider_message_id FROM campaign_dispatch_attempts_by_dispatch "
        "WHERE tenant_id=%s AND dispatch_id=%s AND attempt_number=%s",
        (attempt.tenant_id, attempt.dispatch_id, attempt.attempt_number),
    ).one()
    return bool(
        existing
        and str(getattr(existing, "state", "") or "").casefold() == state
        and (getattr(existing, "provider_message_id", None) or None)
            == (provider_message_id or None)
    )
