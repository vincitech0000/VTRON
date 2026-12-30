"""Durable, idempotent campaign dispatch reservation and provider contracts.

Reservations are written through a Cassandra conditional batch. The idempotency
row and outbox event share the same shard partition, so the reservation and
outbox append are atomic with respect to the LWT.
"""
import hashlib
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol
from uuid import UUID, uuid4

from cassandra.query import BatchStatement


SUPPORTED_CHANNELS = {"whatsapp", "telegram", "email", "sms"}
DISPATCH_STATUSES = {"queued", "sending", "sent", "delivered", "failed", "suppressed"}
IDEMPOTENCY_SHARDS = 64


class DispatchBlocked(Exception):
    """A dispatch cannot proceed safely."""


@dataclass(frozen=True)
class DispatchEligibility:
    eligible: bool
    reason: str | None = None
    template_id: UUID | None = None


@dataclass(frozen=True)
class DispatchReservation:
    dispatch_id: UUID
    event_id: UUID
    idempotency_key: str
    created: bool


@dataclass(frozen=True)
class ProviderSendRequest:
    tenant_id: UUID
    campaign_id: UUID
    dispatch_id: UUID
    contact_id: UUID
    channel: str
    template_id: UUID
    recipient: str
    variables: dict[str, Any]


@dataclass(frozen=True)
class ProviderSendResult:
    provider_message_id: str
    accepted_at: datetime


@dataclass(frozen=True)
class VerifiedDeliveryEvent:
    provider_event_id: str
    provider_message_id: str
    event_type: str
    occurred_at: datetime
    raw_payload: dict[str, Any]


class CampaignProviderAdapter(Protocol):
    """Contract implemented by an explicitly configured provider integration."""

    provider_name: str
    supported_channels: set[str]

    def send(self, request: ProviderSendRequest) -> ProviderSendResult:
        """Submit one message and return the provider's message identifier."""
        ...

    def verify_webhook(
        self, headers: dict[str, str], body: bytes
    ) -> VerifiedDeliveryEvent:
        """Authenticate and normalize one provider callback."""
        ...


_PROVIDER_ADAPTERS: dict[tuple[str, str], CampaignProviderAdapter] = {}


def register_provider_adapter(adapter: CampaignProviderAdapter) -> None:
    """Register an adapter at application startup; duplicate keys are rejected."""
    for channel in adapter.supported_channels:
        if channel not in SUPPORTED_CHANNELS:
            raise ValueError("Provider adapter declares an unsupported channel")
        key = (channel, adapter.provider_name)
        if key in _PROVIDER_ADAPTERS:
            raise ValueError(f"Provider adapter already registered for {key}")
        _PROVIDER_ADAPTERS[key] = adapter


def clear_provider_adapters_for_tests() -> None:
    _PROVIDER_ADAPTERS.clear()


def get_provider_adapter(channel: str) -> CampaignProviderAdapter:
    provider = require_provider_configuration(channel)
    adapter = _PROVIDER_ADAPTERS.get((channel, provider))
    if adapter is None:
        raise DispatchBlocked(
            f"Provider {provider!r} has no installed {channel} adapter"
        )
    return adapter


def recipient_idempotency_key(
    tenant_id: UUID, campaign_id: UUID, contact_id: UUID, channel: str
) -> str:
    """Stable key for one recipient/channel within one campaign."""
    if channel not in SUPPORTED_CHANNELS:
        raise ValueError("Unsupported campaign channel")
    raw = f"vytron:v1:{tenant_id}:{campaign_id}:{contact_id}:{channel}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def idempotency_shard(key: str, shard_count: int = IDEMPOTENCY_SHARDS) -> int:
    if shard_count < 1:
        raise ValueError("shard_count must be positive")
    return int(key[:8], 16) % shard_count


def reserve_dispatch(
    session: Any,
    tenant_id: UUID,
    campaign_id: UUID,
    contact_id: UUID,
    channel: str,
    payload: dict[str, Any],
    now: datetime | None = None,
) -> DispatchReservation:
    """Atomically reserve an idempotency key and append its outbox event.

    Cassandra conditional batches require all statements to target the same
    partition. Both tables therefore use the same deterministic shard key.
    A duplicate returns the original dispatch ID and does not append another
    outbox record.
    """
    key = recipient_idempotency_key(tenant_id, campaign_id, contact_id, channel)
    shard = idempotency_shard(key)
    created_at = now or datetime.now(timezone.utc)
    dispatch_id, event_id = uuid4(), uuid4()
    event_payload = {
        **payload,
        "tenant_id": str(tenant_id),
        "campaign_id": str(campaign_id),
        "contact_id": str(contact_id),
        "dispatch_id": str(dispatch_id),
        "event_id": str(event_id),
        "channel": channel,
        "idempotency_key": key,
        "created_at": created_at.isoformat(),
    }

    batch = BatchStatement()
    batch.add(
        "INSERT INTO campaign_dispatch_idempotency_by_shard "
        "(shard, tenant_id, campaign_id, idempotency_key, dispatch_id, created_at) "
        "VALUES (%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
        (shard, tenant_id, campaign_id, key, dispatch_id, created_at),
    )
    batch.add(
        "INSERT INTO campaign_dispatch_outbox_by_shard "
        "(shard, created_at, event_id, tenant_id, campaign_id, dispatch_id, payload_json) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s)",
        (
            shard, created_at, event_id, tenant_id, campaign_id, dispatch_id,
            json.dumps(event_payload, separators=(",", ":"), sort_keys=True),
        ),
    )
    result = session.execute(batch).one()
    applied = bool(getattr(result, "applied", None))
    if not applied:
        existing = session.execute(
            "SELECT dispatch_id FROM campaign_dispatch_idempotency_by_shard "
            "WHERE shard=%s AND tenant_id=%s AND campaign_id=%s AND idempotency_key=%s",
            (shard, tenant_id, campaign_id, key),
        ).one()
        if not existing:
            raise DispatchBlocked("Idempotency reservation outcome is unknown")
        return DispatchReservation(
            dispatch_id=existing.dispatch_id,
            event_id=UUID(int=0),
            idempotency_key=key,
            created=False,
        )
    return DispatchReservation(dispatch_id, event_id, key, True)


def check_recipient_consent(
    session: Any, tenant_id: UUID, contact_id: UUID, channel: str
) -> DispatchEligibility:
    """Re-read channel consent immediately before dispatch preparation."""
    if channel not in SUPPORTED_CHANNELS:
        return DispatchEligibility(False, "unsupported_channel")
    row = session.execute(
        "SELECT consent_status FROM contact_channel_consent_by_contact "
        "WHERE tenant_id=%s AND contact_id=%s AND channel=%s",
        (tenant_id, contact_id, channel),
    ).one()
    if not row or row.consent_status != "granted":
        return DispatchEligibility(False, "channel_consent_not_granted")
    return DispatchEligibility(True)


def check_approved_template(
    session: Any, tenant_id: UUID, channel: str, content: dict
) -> DispatchEligibility:
    """Require a tenant-owned, channel-matched, approved template."""
    template_value = content.get("template_id")
    if not template_value:
        return DispatchEligibility(False, "approved_template_required")
    try:
        template_id = UUID(str(template_value))
    except (ValueError, TypeError):
        return DispatchEligibility(False, "invalid_template_id")
    row = session.execute(
        "SELECT channel,status FROM templates_by_tenant "
        "WHERE tenant_id=%s AND template_id=%s",
        (tenant_id, template_id),
    ).one()
    if not row:
        return DispatchEligibility(False, "template_not_found")
    if row.channel != channel:
        return DispatchEligibility(False, "template_channel_mismatch")
    if str(row.status or "").casefold() != "approved":
        return DispatchEligibility(False, "template_not_approved")
    return DispatchEligibility(True, template_id=template_id)


def require_provider_configuration(channel: str) -> str:
    """Return provider name only when explicitly enabled; never expose secrets."""
    if channel not in SUPPORTED_CHANNELS:
        raise DispatchBlocked("Unsupported campaign channel")
    prefix = f"VYTRON_{channel.upper()}"
    enabled = os.getenv(f"{prefix}_ENABLED", "").casefold() == "true"
    provider = os.getenv(f"{prefix}_PROVIDER", "").strip()
    credential_ref = os.getenv(f"{prefix}_CREDENTIALS_REF", "").strip()
    if not enabled or not provider or not credential_ref:
        raise DispatchBlocked(
            f"No approved {channel} provider is configured; no dispatch was queued"
        )
    return provider


def evaluate_recipient(
    session: Any,
    tenant_id: UUID,
    contact_id: UUID,
    channel: str,
    content: dict,
) -> DispatchEligibility:
    """Combine independent consent and template gates for a recipient."""
    consent = check_recipient_consent(session, tenant_id, contact_id, channel)
    if not consent.eligible:
        return consent
    return check_approved_template(session, tenant_id, channel, content)


import hmac
import time


def verify_hmac_sha256_webhook(
    secret: str,
    headers: dict[str, str],
    body: bytes,
    *,
    signature_header: str = "x-vytron-signature",
    timestamp_header: str = "x-vytron-timestamp",
    tolerance_seconds: int = 300,
    now_epoch: int | None = None,
) -> bool:
    """Verify timestamped HMAC-SHA256 callbacks using constant-time comparison.

    Provider adapters must translate their native header names and signing
    format before using this helper. It is not a universal provider signature
    format and must not be enabled without provider-specific documentation.
    """
    if not secret or not body or tolerance_seconds < 1:
        return False
    normalized = {str(k).casefold(): str(v).strip() for k, v in headers.items()}
    signature = normalized.get(signature_header.casefold(), "")
    timestamp = normalized.get(timestamp_header.casefold(), "")
    if signature.startswith("sha256="):
        signature = signature[7:]
    if not signature or not timestamp.isdigit():
        return False
    timestamp_value = int(timestamp)
    current = int(time.time()) if now_epoch is None else int(now_epoch)
    if abs(current - timestamp_value) > tolerance_seconds:
        return False
    signed = timestamp.encode("ascii") + b"." + body
    expected = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.casefold())


def webhook_event_shard(
    tenant_id: UUID, provider: str, provider_event_id: str,
    shard_count: int = IDEMPOTENCY_SHARDS,
) -> int:
    if shard_count < 1:
        raise ValueError("shard_count must be positive")
    raw = f"{tenant_id}:{provider}:{provider_event_id}".encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()
    return int(digest[:8], 16) % shard_count


def reserve_verified_webhook_event(
    session: Any,
    tenant_id: UUID,
    provider: str,
    event: VerifiedDeliveryEvent,
    now: datetime | None = None,
) -> bool:
    """Persist one verified callback and its outbox event atomically.

    Duplicate provider event IDs do not append another outbox event. The
    adapter must verify the raw request before constructing this event.
    """
    if not provider.strip() or not event.provider_event_id.strip():
        raise DispatchBlocked("Webhook provider and event ID are required")
    if not event.event_type.strip():
        raise DispatchBlocked("Webhook event type is required")
    shard = webhook_event_shard(tenant_id, provider, event.provider_event_id)
    created_at = now or datetime.now(timezone.utc)
    event_id = uuid4()
    payload = {
        "event_type": "campaign.delivery.webhook.received",
        "tenant_id": str(tenant_id),
        "provider": provider,
        "provider_event_id": event.provider_event_id,
        "provider_message_id": event.provider_message_id,
        "delivery_event_type": event.event_type,
        "occurred_at": event.occurred_at.isoformat(),
        "received_at": created_at.isoformat(),
        "raw_payload": event.raw_payload,
    }
    batch = BatchStatement()
    batch.add(
        "INSERT INTO campaign_webhook_events_by_shard "
        "(shard, tenant_id, provider, provider_event_id, provider_message_id, "
        "event_type, occurred_at, received_at, payload_json) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
        (
            shard, tenant_id, provider, event.provider_event_id,
            event.provider_message_id, event.event_type, event.occurred_at,
            created_at, json.dumps(payload, separators=(",", ":"), sort_keys=True),
        ),
    )
    batch.add(
        "INSERT INTO campaign_dispatch_outbox_by_shard "
        "(shard, created_at, event_id, tenant_id, campaign_id, dispatch_id, payload_json) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s)",
        (
            shard, created_at, event_id, tenant_id, UUID(int=0), UUID(int=0),
            json.dumps(payload, separators=(",", ":"), sort_keys=True),
        ),
    )
    result = session.execute(batch).one()
    return bool(getattr(result, "applied", None))
