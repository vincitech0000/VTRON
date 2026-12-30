"""Durable provider idempotency windows for campaign dispatch attempts.

Some provider idempotency keys expire after a bounded period. This ledger
records the first attempt before external I/O and fails closed after the
provider's documented replay window, avoiding blind duplicate submissions.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from .campaign_dispatch import DispatchBlocked


MIN_IDEMPOTENCY_WINDOW_SECONDS = 60
MAX_IDEMPOTENCY_WINDOW_SECONDS = 7 * 24 * 60 * 60


class IdempotencyWindowExpired(DispatchBlocked):
    """A retry is too old for provider-side idempotency; reconcile manually."""


@dataclass(frozen=True)
class ProviderIdempotencyWindow:
    tenant_id: UUID
    dispatch_id: UUID
    provider: str
    idempotency_key: str
    first_attempt_at: datetime
    expires_at: datetime
    window_seconds: int
    created: bool


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def reserve_provider_idempotency_window(
    session: Any,
    tenant_id: UUID,
    dispatch_id: UUID,
    provider: str,
    idempotency_key: str,
    window_seconds: int,
    now: datetime | None = None,
) -> ProviderIdempotencyWindow:
    """Create or validate the durable replay window for one dispatch/provider.

    The first timestamp is intentionally recorded before the provider request.
    If the process crashes before sending, the window may expire conservatively
    early; this is safer than repeating a message after the provider has
    forgotten the idempotency key.
    """
    if not provider or len(provider) > 80:
        raise DispatchBlocked("Provider idempotency name is invalid")
    if not idempotency_key or len(idempotency_key) > 256:
        raise DispatchBlocked("Provider idempotency key is invalid")
    if (
        not isinstance(window_seconds, int)
        or window_seconds < MIN_IDEMPOTENCY_WINDOW_SECONDS
        or window_seconds > MAX_IDEMPOTENCY_WINDOW_SECONDS
    ):
        raise DispatchBlocked("Provider idempotency window is missing or outside safe bounds")

    current_time = _utc(now or datetime.now(timezone.utc))
    inserted = session.execute(
        "INSERT INTO campaign_provider_idempotency_windows_by_dispatch "
        "(tenant_id,dispatch_id,provider,idempotency_key,first_attempt_at,window_seconds) "
        "VALUES (%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
        (
            tenant_id, dispatch_id, provider, idempotency_key,
            current_time, window_seconds,
        ),
    ).one()
    created = bool(getattr(inserted, "applied", False))
    if created:
        first_attempt_at = current_time
        stored_window_seconds = window_seconds
        stored_provider = provider
        stored_key = idempotency_key
    else:
        existing = session.execute(
            "SELECT provider,idempotency_key,first_attempt_at,window_seconds "
            "FROM campaign_provider_idempotency_windows_by_dispatch "
            "WHERE tenant_id=%s AND dispatch_id=%s",
            (tenant_id, dispatch_id),
        ).one()
        if (
            not existing
            or not existing.first_attempt_at
            or existing.provider != provider
            or existing.idempotency_key != idempotency_key
            or int(existing.window_seconds or 0) != window_seconds
        ):
            raise DispatchBlocked(
                "Provider idempotency identity changed; manual reconciliation is required"
            )
        first_attempt_at = _utc(existing.first_attempt_at)
        stored_window_seconds = int(existing.window_seconds)
        stored_provider = existing.provider
        stored_key = existing.idempotency_key

    expires_at = first_attempt_at + timedelta(seconds=stored_window_seconds)
    if current_time >= expires_at:
        raise IdempotencyWindowExpired(
            "Provider idempotency window expired; manual reconciliation is required"
        )
    return ProviderIdempotencyWindow(
        tenant_id=tenant_id,
        dispatch_id=dispatch_id,
        provider=stored_provider,
        idempotency_key=stored_key,
        first_attempt_at=first_attempt_at,
        expires_at=expires_at,
        window_seconds=stored_window_seconds,
        created=created,
    )
