"""Durable, idempotent campaign dispatch reservation and provider contracts.

Reservations are written through a Cassandra conditional batch. The idempotency
row and outbox event share the same shard partition, so the reservation and
outbox append are atomic with respect to the LWT.
"""
import hashlib
import hmac
import json
import os
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol
from uuid import UUID, uuid1, uuid4

from cassandra.query import BatchStatement
from .telemetry import record_campaign_delivery_event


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
    subject: str | None = None
    body: str | None = None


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
        "event_type": "campaign.dispatch.queued",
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
        dispatch_id = existing.dispatch_id
        created = False
        event_id = UUID(int=0)
    else:
        created = True

    # These tenant-partitioned read projections are intentionally separate
    # writes from the shard LWT. IF NOT EXISTS makes duplicate reservation
    # retries repair a partial projection without resetting a progressed state.
    ledger_values = (
        tenant_id, campaign_id, dispatch_id, contact_id, channel, key,
        "queued", 0, None, None, None, created_at, created_at,
        None, None, None, None,
    )
    session.execute(
        "INSERT INTO campaign_dispatch_by_campaign "
        "(tenant_id,campaign_id,dispatch_id,contact_id,channel,idempotency_key,status,attempt_count,"
        "provider,provider_message_id,last_error,queued_at,updated_at,sent_at,delivered_at,failed_at,suppressed_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
        ledger_values,
    )
    session.execute(
        "INSERT INTO campaign_dispatch_by_id "
        "(tenant_id,dispatch_id,campaign_id,contact_id,channel,idempotency_key,status,attempt_count,"
        "provider,provider_message_id,last_error,queued_at,updated_at,sent_at,delivered_at,failed_at,suppressed_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
        (tenant_id, dispatch_id, campaign_id, contact_id, channel, key,
         "queued", 0, None, None, None, created_at, created_at, None, None, None, None),
    )
    return DispatchReservation(dispatch_id, event_id, key, created)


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
        "SELECT channel,status,subject,body FROM templates_by_tenant "
        "WHERE tenant_id=%s AND template_id=%s",
        (tenant_id, template_id),
    ).one()
    if not row:
        return DispatchEligibility(False, "template_not_found")
    if str(row.channel or "").casefold() != channel:
        return DispatchEligibility(False, "template_channel_mismatch")
    if str(row.status or "").casefold() != "approved":
        return DispatchEligibility(False, "template_not_approved")
    approved_body = str(getattr(row,"body",None) or "")
    approved_subject = str(getattr(row,"subject",None) or "")
    if channel == "email":
        if not approved_subject.strip() or not approved_body.strip():
            return DispatchEligibility(False, "approved_email_template_missing_subject_or_body")
        if content.get("subject") != approved_subject or content.get("body") != approved_body:
            return DispatchEligibility(False, "template_content_mismatch")
    elif content.get("body") != approved_body:
        return DispatchEligibility(False, "template_content_mismatch")
    return DispatchEligibility(
        True, template_id=template_id, subject=approved_subject or None, body=approved_body or None
    )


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
            shard, created_at, event_id, tenant_id, None, None,
            json.dumps(payload, separators=(",", ":"), sort_keys=True),
        ),
    )
    result = session.execute(batch).one()
    return bool(getattr(result, "applied", None))


# Provider message correlation and retryable delivery-state application.
DELIVERY_EVENT_STATUS = {
    "accepted": "sent",
    "sent": "sent",
    "delivered": "delivered",
    "read": "delivered",
    "failed": "failed",
    "undelivered": "failed",
    "email.sent": "sent",
    "email.delivery_delayed": "sent",
    "email.delivered": "delivered",
    "email.opened": "delivered",
    "email.clicked": "delivered",
    "email.complained": "delivered",
    "email.bounced": "failed",
    "email.failed": "failed",
    "email.suppressed": "suppressed",
}
_DELIVERY_RANK = {"queued": 0, "sending": 1, "sent": 2, "failed": 3, "suppressed": 3, "delivered": 4}


def register_provider_message(
    session: Any, tenant_id: UUID, provider: str,
    provider_message_id: str, dispatch_id: UUID, now: datetime | None = None,
) -> None:
    """Persist the provider message correlation after an adapter accepts a send."""
    if not provider.strip() or not provider_message_id.strip():
        raise DispatchBlocked("Provider and provider message ID are required")
    dispatch = session.execute(
        "SELECT campaign_id FROM campaign_dispatch_by_id WHERE tenant_id=%s AND dispatch_id=%s",
        (tenant_id, dispatch_id),
    ).one()
    if not dispatch:
        raise DispatchBlocked("Dispatch does not exist in this tenant")
    result = session.execute(
        "INSERT INTO provider_message_dispatch_by_provider "
        "(tenant_id,provider,provider_message_id,dispatch_id,campaign_id,created_at) "
        "VALUES (%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
        (tenant_id, provider, provider_message_id, dispatch_id, dispatch.campaign_id,
         now or datetime.now(timezone.utc)),
    ).one()
    if result is not None and not bool(getattr(result, "applied", True)):
        existing = session.execute(
            "SELECT dispatch_id FROM provider_message_dispatch_by_provider "
            "WHERE tenant_id=%s AND provider=%s AND provider_message_id=%s",
            (tenant_id, provider, provider_message_id),
        ).one()
        if not existing or existing.dispatch_id != dispatch_id:
            raise DispatchBlocked("Provider message ID is already mapped to another dispatch")


def withdraw_email_consent_for_complaint(
    session: Any,
    tenant_id: UUID,
    contact_id: UUID,
    occurred_at: datetime,
) -> bool:
    """Withdraw Email consent for a Resend complaint without clobbering later re-consent."""
    complaint_at = (
        occurred_at.replace(tzinfo=timezone.utc)
        if occurred_at.tzinfo is None
        else occurred_at.astimezone(timezone.utc)
    )
    existing = session.execute(
        "SELECT consent_status,updated_at FROM contact_channel_consent_by_contact "
        "WHERE tenant_id=%s AND contact_id=%s AND channel=%s",
        (tenant_id, contact_id, "email"),
    ).one()
    if not existing:
        result = session.execute(
            "INSERT INTO contact_channel_consent_by_contact "
            "(tenant_id,contact_id,channel,consent_status,source,captured_at,revoked_at,updated_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
            (
                tenant_id, contact_id, "email", "withdrawn",
                "resend_webhook_complaint", None, complaint_at, complaint_at,
            ),
        ).one()
        return bool(getattr(result, "applied", False))

    current_status = str(existing.consent_status or "unknown").casefold()
    if current_status != "granted":
        return False
    current_updated = existing.updated_at
    if current_updated is not None:
        current_updated = (
            current_updated.replace(tzinfo=timezone.utc)
            if current_updated.tzinfo is None
            else current_updated.astimezone(timezone.utc)
        )
        # A later explicit manual consent action takes precedence over a
        # delayed/replayed complaint callback from an earlier point in time.
        if current_updated > complaint_at:
            return False
        result = session.execute(
            "UPDATE contact_channel_consent_by_contact "
            "SET consent_status=%s,source=%s,revoked_at=%s,updated_at=%s "
            "WHERE tenant_id=%s AND contact_id=%s AND channel=%s "
            "IF consent_status=%s AND updated_at=%s",
            (
                "withdrawn", "resend_webhook_complaint", complaint_at, complaint_at,
                tenant_id, contact_id, "email", current_status, existing.updated_at,
            ),
        ).one()
    else:
        result = session.execute(
            "UPDATE contact_channel_consent_by_contact "
            "SET consent_status=%s,source=%s,revoked_at=%s,updated_at=%s "
            "WHERE tenant_id=%s AND contact_id=%s AND channel=%s "
            "IF consent_status=%s",
            (
                "withdrawn", "resend_webhook_complaint", complaint_at, complaint_at,
                tenant_id, contact_id, "email", current_status,
            ),
        ).one()
    return bool(getattr(result, "applied", False))


DELIVERY_EVENT_LEASE_SECONDS = 60
DELIVERY_EVENT_RETRY_BASE_SECONDS = 5
DELIVERY_EVENT_RETRY_MAX_SECONDS = 300
DELIVERY_EVENT_MAX_ATTEMPTS = 10


def _delivery_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


@dataclass(frozen=True)
class DeliveryEventClaim:
    tenant_id: UUID
    dispatch_id: UUID
    provider_event_id: str
    worker_id: str
    lease_token: UUID
    lease_until: datetime
    attempts: int


@dataclass(frozen=True)
class DeliveryEventDeferral:
    retry_at: datetime | None
    terminal: bool


def prepare_delivery_event_processing_record(
    session: Any,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Resolve the dispatch and durably create the pending event ledger row.

    This phase is safe to run concurrently. The processing-row LWT is the
    uniqueness gate; the event history row is appended in the same
    same-partition conditional batch only by the first reserver.
    """
    try:
        tenant_id = UUID(str(payload["tenant_id"]))
        provider = str(payload["provider"])
        provider_event_id = str(payload["provider_event_id"])
        provider_message_id = str(payload["provider_message_id"])
        occurred_at = datetime.fromisoformat(
            str(payload["occurred_at"]).replace("Z", "+00:00")
        )
        received_at_value = payload.get("received_at")
        received_at = (
            datetime.fromisoformat(str(received_at_value).replace("Z", "+00:00"))
            if received_at_value
            else datetime.now(timezone.utc)
        )
    except (KeyError, ValueError, TypeError) as exc:
        raise DispatchBlocked("Malformed verified delivery event") from exc
    occurred_at = _delivery_utc(occurred_at)
    received_at = _delivery_utc(received_at)
    normalized = str(payload.get("delivery_event_type", "")).casefold()
    if normalized not in DELIVERY_EVENT_STATUS:
        raise DispatchBlocked("Unsupported provider delivery event type")
    if not provider or not provider_event_id or not provider_message_id:
        raise DispatchBlocked("Verified delivery event is missing its provider identity")

    mapping = session.execute(
        "SELECT dispatch_id,campaign_id FROM provider_message_dispatch_by_provider "
        "WHERE tenant_id=%s AND provider=%s AND provider_message_id=%s",
        (tenant_id, provider, provider_message_id),
    ).one()
    if not mapping:
        # A tenant Resend account can also emit callbacks for messages sent
        # outside VYTRON. They must not block this Kafka partition.
        return {
            "tenant_id": tenant_id,
            "dispatch_id": None,
            "provider_event_id": provider_event_id,
            "processed": True,
            "unmatched": True,
        }
    dispatch_id = mapping.dispatch_id
    event_key = (tenant_id, dispatch_id, provider_event_id)
    existing = session.execute(
        "SELECT processed,terminal FROM campaign_delivery_event_processing_by_dispatch "
        "WHERE tenant_id=%s AND dispatch_id=%s AND provider_event_id=%s",
        event_key,
    ).one()
    if not existing:
        event_batch = BatchStatement()
        event_batch.add(
            "INSERT INTO campaign_delivery_event_processing_by_dispatch "
            "(tenant_id,dispatch_id,provider_event_id,provider,event_type,occurred_at,received_at,processed,terminal,attempts,last_error,payload_json,replay_count,last_replayed_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
            (
                tenant_id, dispatch_id, provider_event_id, provider, normalized,
                occurred_at, received_at, False, False, 0, None,
                json.dumps(payload, separators=(",", ":"), sort_keys=True), 0, None,
            ),
        )
        event_batch.add(
            "INSERT INTO campaign_delivery_events_by_dispatch "
            "(tenant_id,dispatch_id,event_id,event_type,provider,provider_event_id,payload_json,occurred_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                tenant_id, dispatch_id, uuid1(), normalized, provider,
                provider_event_id,
                json.dumps(payload, separators=(",", ":"), sort_keys=True),
                occurred_at,
            ),
        )
        session.execute(event_batch).one()
        existing = session.execute(
            "SELECT processed,terminal FROM campaign_delivery_event_processing_by_dispatch "
            "WHERE tenant_id=%s AND dispatch_id=%s AND provider_event_id=%s",
            event_key,
        ).one()
    if not existing:
        raise DispatchBlocked("Delivery event processing record could not be reserved")
    return {
        "tenant_id": tenant_id,
        "dispatch_id": dispatch_id,
        "provider_event_id": provider_event_id,
        "processed": bool(existing.processed),
        "terminal": bool(getattr(existing, "terminal", False)),
        "campaign_id": mapping.campaign_id,
    }


def claim_delivery_event_processing(
    session: Any,
    tenant_id: UUID,
    dispatch_id: UUID,
    provider_event_id: str,
    worker_id: str,
    now: datetime | None = None,
    lease_seconds: int = DELIVERY_EVENT_LEASE_SECONDS,
) -> DeliveryEventClaim | None:
    """Claim one pending event; concurrent workers and unexpired leases are excluded."""
    if not worker_id or len(worker_id) > 160:
        raise ValueError("worker_id must be between 1 and 160 characters")
    if lease_seconds < 5 or lease_seconds > 900:
        raise ValueError("lease_seconds must be between 5 and 900")
    current_time = _delivery_utc(now or datetime.now(timezone.utc))
    processing = session.execute(
        "SELECT processed,terminal FROM campaign_delivery_event_processing_by_dispatch "
        "WHERE tenant_id=%s AND dispatch_id=%s AND provider_event_id=%s",
        (tenant_id, dispatch_id, provider_event_id),
    ).one()
    if not processing or bool(processing.processed) or bool(getattr(processing, "terminal", False)):
        return None

    existing = session.execute(
        "SELECT lease_token,lease_until,attempts FROM campaign_delivery_event_claims_by_dispatch "
        "WHERE tenant_id=%s AND dispatch_id=%s AND provider_event_id=%s",
        (tenant_id, dispatch_id, provider_event_id),
    ).one()
    lease_token = uuid4()
    lease_until = current_time + timedelta(seconds=lease_seconds)
    if not existing:
        result = session.execute(
            "INSERT INTO campaign_delivery_event_claims_by_dispatch "
            "(tenant_id,dispatch_id,provider_event_id,worker_id,lease_token,lease_until,claimed_at,attempts) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
            (
                tenant_id, dispatch_id, provider_event_id, worker_id, lease_token,
                lease_until, current_time, 1,
            ),
        ).one()
        attempts = 1
    else:
        old_until = existing.lease_until
        if old_until is not None and _delivery_utc(old_until) > current_time:
            return None
        old_token = existing.lease_token
        attempts = int(existing.attempts or 0) + 1
        result = session.execute(
            "UPDATE campaign_delivery_event_claims_by_dispatch "
            "SET worker_id=%s,lease_token=%s,lease_until=%s,claimed_at=%s,attempts=%s "
            "WHERE tenant_id=%s AND dispatch_id=%s AND provider_event_id=%s "
            "IF lease_token=%s AND lease_until=%s",
            (
                worker_id, lease_token, lease_until, current_time, attempts,
                tenant_id, dispatch_id, provider_event_id, old_token, old_until,
            ),
        ).one()
    if not bool(getattr(result, "applied", False)):
        return None
    return DeliveryEventClaim(
        tenant_id, dispatch_id, provider_event_id, worker_id,
        lease_token, lease_until, attempts,
    )


def verify_delivery_event_claim(
    session: Any,
    claim: DeliveryEventClaim,
    now: datetime | None = None,
) -> bool:
    current_time = _delivery_utc(now or datetime.now(timezone.utc))
    row = session.execute(
        "SELECT lease_token,lease_until FROM campaign_delivery_event_claims_by_dispatch "
        "WHERE tenant_id=%s AND dispatch_id=%s AND provider_event_id=%s",
        (claim.tenant_id, claim.dispatch_id, claim.provider_event_id),
    ).one()
    return bool(
        row
        and row.lease_token == claim.lease_token
        and row.lease_until is not None
        and _delivery_utc(row.lease_until) > current_time
    )


def complete_delivery_event_claim(
    session: Any,
    claim: DeliveryEventClaim,
    now: datetime | None = None,
) -> bool:
    """Release a successfully processed claim after the processing row is complete."""
    result = session.execute(
        "DELETE FROM campaign_delivery_event_claims_by_dispatch "
        "WHERE tenant_id=%s AND dispatch_id=%s AND provider_event_id=%s IF lease_token=%s",
        (
            claim.tenant_id, claim.dispatch_id, claim.provider_event_id,
            claim.lease_token,
        ),
    ).one()
    return bool(getattr(result, "applied", False))


def defer_delivery_event_claim(
    session: Any,
    claim: DeliveryEventClaim,
    error: str,
    now: datetime | None = None,
) -> DeliveryEventDeferral | None:
    """Record a retry/backoff, or terminally close a callback after max attempts."""
    current_time = _delivery_utc(now or datetime.now(timezone.utc))
    message = str(error)[:1000]
    if not verify_delivery_event_claim(session, claim, now=current_time):
        return None

    if claim.attempts >= DELIVERY_EVENT_MAX_ATTEMPTS:
        result = session.execute(
            "UPDATE campaign_delivery_event_processing_by_dispatch "
            "SET attempts=%s,last_error=%s,terminal=%s "
            "WHERE tenant_id=%s AND dispatch_id=%s AND provider_event_id=%s "
            "IF processed=%s AND terminal=%s",
            (
                claim.attempts, message, True, claim.tenant_id,
                claim.dispatch_id, claim.provider_event_id, False, False,
            ),
        ).one()
        if not bool(getattr(result, "applied", False)):
            return None
        complete_delivery_event_claim(session, claim, now=current_time)
        return DeliveryEventDeferral(retry_at=None, terminal=True)

    delay = min(
        DELIVERY_EVENT_RETRY_BASE_SECONDS * (2 ** max(0, claim.attempts - 1)),
        DELIVERY_EVENT_RETRY_MAX_SECONDS,
    )
    retry_at = current_time + timedelta(seconds=delay)
    result = session.execute(
        "UPDATE campaign_delivery_event_claims_by_dispatch "
        "SET lease_until=%s,worker_id=%s "
        "WHERE tenant_id=%s AND dispatch_id=%s AND provider_event_id=%s "
        "IF lease_token=%s",
        (
            retry_at, None, claim.tenant_id, claim.dispatch_id,
            claim.provider_event_id, claim.lease_token,
        ),
    ).one()
    if not bool(getattr(result, "applied", False)):
        return None
    session.execute(
        "UPDATE campaign_delivery_event_processing_by_dispatch "
        "SET attempts=%s,last_error=%s "
        "WHERE tenant_id=%s AND dispatch_id=%s AND provider_event_id=%s",
        (
            claim.attempts, message, claim.tenant_id,
            claim.dispatch_id, claim.provider_event_id,
        ),
    )
    return DeliveryEventDeferral(retry_at=retry_at, terminal=False)


def apply_verified_delivery_event(
    session: Any,
    payload: dict[str, Any],
    claim: DeliveryEventClaim | None = None,
) -> dict[str, Any]:
    """Apply a normalized, previously signature-verified provider callback.

    The processing row remains pending until both dispatch projections are
    updated. A worker crash can therefore replay the same event safely.
    """
    try:
        tenant_id = UUID(str(payload["tenant_id"]))
        provider = str(payload["provider"])
        provider_event_id = str(payload["provider_event_id"])
        provider_message_id = str(payload["provider_message_id"])
        occurred_at = _delivery_utc(
            datetime.fromisoformat(str(payload["occurred_at"]).replace("Z", "+00:00"))
        )
    except (KeyError, ValueError, TypeError) as exc:
        raise DispatchBlocked("Malformed verified delivery event") from exc
    normalized = str(payload.get("delivery_event_type", "")).casefold()
    target_status = DELIVERY_EVENT_STATUS.get(normalized)
    if not target_status:
        raise DispatchBlocked("Unsupported provider delivery event type")

    mapping = session.execute(
        "SELECT dispatch_id,campaign_id FROM provider_message_dispatch_by_provider "
        "WHERE tenant_id=%s AND provider=%s AND provider_message_id=%s",
        (tenant_id, provider, provider_message_id),
    ).one()
    if not mapping:
        raise DispatchBlocked("Provider message is not correlated to a VYTRON dispatch")
    dispatch_id, campaign_id = mapping.dispatch_id, mapping.campaign_id
    event_key = (tenant_id, dispatch_id, provider_event_id)
    existing = session.execute(
        "SELECT processed FROM campaign_delivery_event_processing_by_dispatch "
        "WHERE tenant_id=%s AND dispatch_id=%s AND provider_event_id=%s",
        event_key,
    ).one()
    if existing and existing.processed:
        return {"applied": False, "duplicate": True, "dispatch_id": str(dispatch_id)}
    if claim is not None and (
        claim.tenant_id != tenant_id
        or claim.dispatch_id != dispatch_id
        or claim.provider_event_id != provider_event_id
        or not verify_delivery_event_claim(session, claim)
    ):
        raise DispatchBlocked("Delivery event lease expired or is no longer owned")

    if not existing:
        event_batch = BatchStatement()
        event_batch.add(
            "INSERT INTO campaign_delivery_event_processing_by_dispatch "
            "(tenant_id,dispatch_id,provider_event_id,provider,event_type,occurred_at,processed) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
            (tenant_id, dispatch_id, provider_event_id, provider, normalized, occurred_at, False),
        )
        event_batch.add(
            "INSERT INTO campaign_delivery_events_by_dispatch "
            "(tenant_id,dispatch_id,event_id,event_type,provider,provider_event_id,payload_json,occurred_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            (tenant_id, dispatch_id, uuid1(), normalized, provider, provider_event_id,
             json.dumps(payload, separators=(",", ":"), sort_keys=True), occurred_at),
        )
        session.execute(event_batch).one()
        existing = session.execute(
            "SELECT processed FROM campaign_delivery_event_processing_by_dispatch "
            "WHERE tenant_id=%s AND dispatch_id=%s AND provider_event_id=%s",
            event_key,
        ).one()
        if existing and existing.processed:
            return {"applied": False, "duplicate": True, "dispatch_id": str(dispatch_id)}

    row = session.execute(
        "SELECT status,contact_id,channel FROM campaign_dispatch_by_id WHERE tenant_id=%s AND dispatch_id=%s",
        (tenant_id, dispatch_id),
    ).one()
    if not row:
        raise DispatchBlocked("Correlated dispatch record is missing")
    if normalized == "email.complained" and provider.casefold() == "resend":
        contact_id = getattr(row, "contact_id", None)
        if not contact_id:
            raise DispatchBlocked("Resend complaint cannot be applied without the dispatch contact")
        withdraw_email_consent_for_complaint(
            session, tenant_id, contact_id, occurred_at
        )
    current = str(row.status or "queued")
    next_status = target_status
    if _DELIVERY_RANK.get(current, -1) > _DELIVERY_RANK[target_status]:
        next_status = current
    elif current == "delivered":
        next_status = "delivered"
    elif current == "suppressed" and target_status != "delivered":
        next_status = "suppressed"

    updated_at = datetime.now(timezone.utc)
    timestamp_column = {
        "sent": "sent_at",
        "delivered": "delivered_at",
        "failed": "failed_at",
        "suppressed": "suppressed_at",
    }.get(next_status) if next_status != current else None
    assignments = ["status=%s", "updated_at=%s"]
    values: list[Any] = [next_status, updated_at]
    if timestamp_column:
        assignments.append(f"{timestamp_column}=%s")
        values.append(occurred_at)
    if next_status == "failed" and next_status != current:
        assignments.append("last_error=%s")
        values.append(str(payload.get("raw_payload", {}).get("reason", "Provider reported delivery failure"))[:1000])
    elif next_status == "delivered" and current != "delivered":
        assignments.append("last_error=%s")
        values.append(None)
    values.extend([tenant_id, dispatch_id])
    session.execute(
        "UPDATE campaign_dispatch_by_id SET " + ",".join(assignments)
        + " WHERE tenant_id=%s AND dispatch_id=%s",
        tuple(values),
    )
    campaign_values = list(values[:-2]) + [tenant_id, campaign_id, dispatch_id]
    session.execute(
        "UPDATE campaign_dispatch_by_campaign SET " + ",".join(assignments)
        + " WHERE tenant_id=%s AND campaign_id=%s AND dispatch_id=%s",
        tuple(campaign_values),
    )
    if claim is None:
        session.execute(
            "UPDATE campaign_delivery_event_processing_by_dispatch SET processed=%s "
            "WHERE tenant_id=%s AND dispatch_id=%s AND provider_event_id=%s",
            (True, tenant_id, dispatch_id, provider_event_id),
        )
    else:
        if not verify_delivery_event_claim(session, claim):
            raise DispatchBlocked("Delivery event lease expired before completion")
        completed = session.execute(
            "UPDATE campaign_delivery_event_processing_by_dispatch "
            "SET processed=%s,attempts=%s,last_error=%s "
            "WHERE tenant_id=%s AND dispatch_id=%s AND provider_event_id=%s IF processed=%s",
            (
                True, claim.attempts, None, tenant_id, dispatch_id,
                provider_event_id, False,
            ),
        ).one()
        if not bool(getattr(completed, "applied", False)):
            current_processing = session.execute(
                "SELECT processed FROM campaign_delivery_event_processing_by_dispatch "
                "WHERE tenant_id=%s AND dispatch_id=%s AND provider_event_id=%s",
                (tenant_id, dispatch_id, provider_event_id),
            ).one()
            if not current_processing or not current_processing.processed:
                raise DispatchBlocked("Delivery event processing completion lost its conditional update")
        complete_delivery_event_claim(session, claim)

    if next_status != current and next_status in {"delivered", "failed", "suppressed", "sent"}:
        raw_payload = payload.get("raw_payload")
        raw_reason = raw_payload.get("reason") if isinstance(raw_payload, dict) else None
        record_campaign_delivery_event(
            session,
            tenant_id,
            campaign_id,
            dispatch_id,
            getattr(row, "channel", ""),
            next_status,
            occurred_at,
            str(raw_reason or "provider_reported_failure") if next_status == "failed" else None,
        )
    return {
        "applied": True,
        "duplicate": False,
        "dispatch_id": str(dispatch_id),
        "status": next_status,
    }


# Owner-requested delivery callback replay. Replay commands are durable in a
# shard queue and carry only the already verified, normalized callback payload.
DELIVERY_REPLAY_LEASE_SECONDS = 60
DELIVERY_REPLAY_RETRY_MAX_SECONDS = 300
DELIVERY_REPLAY_ZERO_TOKEN = UUID(int=0)


@dataclass(frozen=True)
class DeliveryReplayClaim:
    shard: int
    replay_id: UUID
    tenant_id: UUID
    campaign_id: UUID
    dispatch_id: UUID
    provider_event_id: str
    payload_json: str
    requested_by: UUID
    reason: str | None
    requested_at: datetime
    worker_id: str
    lease_token: UUID
    lease_until: datetime
    attempts: int


def enqueue_delivery_event_replay(
    session: Any,
    tenant_id: UUID,
    campaign_id: UUID,
    dispatch_id: UUID,
    provider_event_id: str,
    payload: dict[str, Any],
    requested_by: UUID,
    reason: str | None = None,
    now: datetime | None = None,
) -> UUID:
    """Append an owner-authorized replay command; never publishes to Kafka."""
    if not isinstance(payload, dict):
        raise DispatchBlocked("Stored delivery event payload is unavailable")
    if (
        str(payload.get("tenant_id")) != str(tenant_id)
        or str(payload.get("provider_event_id")) != str(provider_event_id)
        or not payload.get("provider")
        or payload.get("event_type") != "campaign.delivery.webhook.received"
    ):
        raise DispatchBlocked("Stored delivery event payload does not match the replay target")
    if not payload.get("provider_message_id") or not payload.get("delivery_event_type"):
        raise DispatchBlocked("Stored delivery event payload is incomplete")
    shard = webhook_event_shard(tenant_id, str(payload["provider"]), provider_event_id)
    current_time = _delivery_utc(now or datetime.now(timezone.utc))
    replay_id = uuid1()
    replay_reason = str(reason).strip()[:500] if reason else None
    payload_json = json.dumps(payload, separators=(",", ":"), sort_keys=True)
    queue_result = session.execute(
        "INSERT INTO campaign_delivery_replay_requests_by_shard "
        "(shard,replay_id,tenant_id,campaign_id,dispatch_id,provider_event_id,payload_json,"
        "requested_by,reason,requested_at,worker_id,lease_token,lease_until,attempts,last_error) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
        (
            shard, replay_id, tenant_id, campaign_id, dispatch_id, provider_event_id,
            payload_json, requested_by, replay_reason, current_time, None,
            DELIVERY_REPLAY_ZERO_TOKEN, current_time - timedelta(seconds=1), 0, None,
        ),
    ).one()
    if not bool(getattr(queue_result, "applied", False)):
        raise DispatchBlocked("Delivery replay request could not be reserved")
    session.execute(
        "INSERT INTO campaign_delivery_replay_history_by_dispatch "
        "(tenant_id,dispatch_id,replay_id,provider_event_id,requested_by,reason,requested_at,status) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
        (
            tenant_id, dispatch_id, replay_id, provider_event_id, requested_by,
            replay_reason, current_time, "queued",
        ),
    )
    return replay_id


def claim_delivery_replay_request(
    session: Any,
    shard: int,
    replay_id: UUID,
    worker_id: str,
    now: datetime | None = None,
    lease_seconds: int = DELIVERY_REPLAY_LEASE_SECONDS,
) -> DeliveryReplayClaim | None:
    """Lease a replay command; expired leases can be recovered by any replica."""
    if not 0 <= shard < IDEMPOTENCY_SHARDS:
        raise ValueError("Invalid delivery replay shard")
    if not worker_id or len(worker_id) > 160:
        raise ValueError("worker_id must be between 1 and 160 characters")
    if lease_seconds < 5 or lease_seconds > 900:
        raise ValueError("lease_seconds must be between 5 and 900")
    current_time = _delivery_utc(now or datetime.now(timezone.utc))
    row = session.execute(
        "SELECT tenant_id,campaign_id,dispatch_id,provider_event_id,payload_json,requested_by,"
        "reason,requested_at,worker_id,lease_token,lease_until,attempts "
        "FROM campaign_delivery_replay_requests_by_shard WHERE shard=%s AND replay_id=%s",
        (shard, replay_id),
    ).one()
    if not row or (row.lease_until and _delivery_utc(row.lease_until) > current_time):
        return None
    old_token, old_until = row.lease_token, row.lease_until
    if old_token is None or old_until is None:
        return None
    token = uuid4()
    lease_until = current_time + timedelta(seconds=lease_seconds)
    attempts = int(row.attempts or 0) + 1
    result = session.execute(
        "UPDATE campaign_delivery_replay_requests_by_shard "
        "SET worker_id=%s,lease_token=%s,lease_until=%s,attempts=%s "
        "WHERE shard=%s AND replay_id=%s IF lease_token=%s AND lease_until=%s",
        (
            worker_id, token, lease_until, attempts, shard, replay_id,
            old_token, old_until,
        ),
    ).one()
    if not bool(getattr(result, "applied", False)):
        return None
    return DeliveryReplayClaim(
        shard, replay_id, row.tenant_id, row.campaign_id, row.dispatch_id,
        str(row.provider_event_id), str(row.payload_json), row.requested_by,
        row.reason, row.requested_at, worker_id, token, lease_until, attempts,
    )


def reopen_terminal_delivery_event_for_replay(
    session: Any,
    claim: DeliveryReplayClaim,
    now: datetime | None = None,
) -> bool:
    """Clear terminal only after a durable replay command has been leased."""
    current_time = _delivery_utc(now or datetime.now(timezone.utc))
    key = (claim.tenant_id, claim.dispatch_id, claim.provider_event_id)
    row = session.execute(
        "SELECT processed,terminal,replay_count FROM campaign_delivery_event_processing_by_dispatch "
        "WHERE tenant_id=%s AND dispatch_id=%s AND provider_event_id=%s",
        key,
    ).one()
    if not row or bool(row.processed):
        return False
    if not bool(getattr(row, "terminal", False)):
        # A previous replay worker may have reopened the event before it
        # crashed. The durable command remains responsible for finishing it.
        return True
    result = session.execute(
        "UPDATE campaign_delivery_event_processing_by_dispatch "
        "SET terminal=%s,last_error=%s,replay_count=%s,last_replayed_at=%s "
        "WHERE tenant_id=%s AND dispatch_id=%s AND provider_event_id=%s "
        "IF processed=%s AND terminal=%s",
        (
            False, None, int(getattr(row, "replay_count", 0) or 0) + 1,
            current_time, claim.tenant_id, claim.dispatch_id,
            claim.provider_event_id, False, True,
        ),
    ).one()
    if bool(getattr(result, "applied", False)):
        return True
    current = session.execute(
        "SELECT processed,terminal FROM campaign_delivery_event_processing_by_dispatch "
        "WHERE tenant_id=%s AND dispatch_id=%s AND provider_event_id=%s",
        key,
    ).one()
    return bool(current and not current.processed and not getattr(current, "terminal", False))


def defer_delivery_replay_claim(
    session: Any,
    claim: DeliveryReplayClaim,
    error: str,
    retry_at: datetime | None = None,
    now: datetime | None = None,
) -> bool:
    """Release a replay lease with bounded backoff while retaining the command."""
    current_time = _delivery_utc(now or datetime.now(timezone.utc))
    delay = min(
        DELIVERY_EVENT_RETRY_BASE_SECONDS * (2 ** max(0, claim.attempts - 1)),
        DELIVERY_REPLAY_RETRY_MAX_SECONDS,
    )
    due_at = _delivery_utc(retry_at) if retry_at else current_time + timedelta(seconds=delay)
    message = str(error)[:1000]
    result = session.execute(
        "UPDATE campaign_delivery_replay_requests_by_shard "
        "SET worker_id=%s,lease_until=%s,last_error=%s "
        "WHERE shard=%s AND replay_id=%s IF lease_token=%s",
        (
            None, due_at, message, claim.shard, claim.replay_id,
            claim.lease_token,
        ),
    ).one()
    if not bool(getattr(result, "applied", False)):
        return False
    session.execute(
        "INSERT INTO campaign_delivery_replay_history_by_dispatch "
        "(tenant_id,dispatch_id,replay_id,provider_event_id,requested_by,reason,requested_at,status,last_error) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
        (
            claim.tenant_id, claim.dispatch_id, claim.replay_id,
            claim.provider_event_id, claim.requested_by, claim.reason,
            claim.requested_at, "retrying", message,
        ),
    )
    session.execute(
        "UPDATE campaign_delivery_replay_history_by_dispatch "
        "SET status=%s,last_error=%s "
        "WHERE tenant_id=%s AND dispatch_id=%s AND replay_id=%s",
        (
            "retrying", message, claim.tenant_id, claim.dispatch_id,
            claim.replay_id,
        ),
    )
    return True


def complete_delivery_replay_claim(
    session: Any,
    claim: DeliveryReplayClaim,
    outcome: str,
    error: str | None = None,
    now: datetime | None = None,
) -> bool:
    """Persist replay outcome before removing its durable queue command."""
    completed_at = _delivery_utc(now or datetime.now(timezone.utc))
    status = "dead_letter" if outcome == "dead_letter" else "completed"
    session.execute(
        "INSERT INTO campaign_delivery_replay_history_by_dispatch "
        "(tenant_id,dispatch_id,replay_id,provider_event_id,requested_by,reason,requested_at,status) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
        (
            claim.tenant_id, claim.dispatch_id, claim.replay_id,
            claim.provider_event_id, claim.requested_by, claim.reason,
            claim.requested_at, status,
        ),
    )
    session.execute(
        "UPDATE campaign_delivery_replay_history_by_dispatch "
        "SET status=%s,completed_at=%s,outcome=%s,last_error=%s "
        "WHERE tenant_id=%s AND dispatch_id=%s AND replay_id=%s",
        (
            status, completed_at, str(outcome)[:80],
            str(error)[:1000] if error else None,
            claim.tenant_id, claim.dispatch_id, claim.replay_id,
        ),
    )
    result = session.execute(
        "DELETE FROM campaign_delivery_replay_requests_by_shard "
        "WHERE shard=%s AND replay_id=%s IF lease_token=%s",
        (claim.shard, claim.replay_id, claim.lease_token),
    ).one()
    return bool(getattr(result, "applied", False))


# Bounded retry policy for transient provider failures. Permanent failures,
# consent withdrawals, and missing configuration must never enter this queue.
RETRY_BASE_SECONDS = 30
RETRY_MAX_SECONDS = 3600
RETRY_MAX_ATTEMPTS = 5


def dispatch_retry_shard(tenant_id: UUID, dispatch_id: UUID, shard_count: int = IDEMPOTENCY_SHARDS) -> int:
    raw = f"{tenant_id}:{dispatch_id}:retry".encode("utf-8")
    return int(hashlib.sha256(raw).hexdigest()[:8], 16) % shard_count


def schedule_dispatch_retry(
    session: Any,
    tenant_id: UUID,
    campaign_id: UUID,
    dispatch_id: UUID,
    attempt_count: int,
    error_code: str,
    now: datetime | None = None,
) -> datetime:
    """Schedule a transient failure with capped exponential backoff.

    Caller must classify the provider error as transient and must have already
    rechecked tenant ownership, consent, and campaign state.
    """
    if attempt_count < 1 or attempt_count > RETRY_MAX_ATTEMPTS:
        raise DispatchBlocked("Dispatch retry limit reached")
    if error_code not in {"rate_limited", "timeout", "provider_unavailable", "temporary_network_error"}:
        raise DispatchBlocked("This provider error is not retryable")
    delay = min(RETRY_BASE_SECONDS * (2 ** (attempt_count - 1)), RETRY_MAX_SECONDS)
    scheduled_at = (now or datetime.now(timezone.utc)) + timedelta(seconds=delay)
    shard = dispatch_retry_shard(tenant_id, dispatch_id)
    created_at = now or datetime.now(timezone.utc)
    session.execute(
        "INSERT INTO campaign_dispatch_retry_by_shard "
        "(shard,due_at,tenant_id,campaign_id,dispatch_id,attempt_count,error_code,created_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
        (shard, scheduled_at, tenant_id, campaign_id, dispatch_id, attempt_count, error_code,
         created_at),
    )
    session.execute(
        "UPDATE campaign_dispatch_by_id SET status=%s,attempt_count=%s,last_error=%s,updated_at=%s "
        "WHERE tenant_id=%s AND dispatch_id=%s",
        ("queued", attempt_count, error_code, created_at, tenant_id, dispatch_id),
    )
    session.execute(
        "UPDATE campaign_dispatch_by_campaign SET status=%s,attempt_count=%s,last_error=%s,updated_at=%s "
        "WHERE tenant_id=%s AND campaign_id=%s AND dispatch_id=%s",
        ("queued", attempt_count, error_code, created_at, tenant_id, campaign_id, dispatch_id),
    )
    return scheduled_at


# Lease claims for due retry rows. The claim table shares the retry shard so
# conditional insert/update operations are single-partition LWTs.
RETRY_LEASE_SECONDS = 90


def _retry_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def claim_due_dispatch_retries(
    session: Any,
    shard: int,
    worker_id: str,
    now: datetime | None = None,
    lease_seconds: int = RETRY_LEASE_SECONDS,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Claim due retries once per lease; expired claims can be taken over safely."""
    if shard < 0 or shard >= IDEMPOTENCY_SHARDS:
        raise ValueError("Invalid retry shard")
    if not worker_id or len(worker_id) > 160:
        raise ValueError("worker_id must be between 1 and 160 characters")
    if lease_seconds < 5 or lease_seconds > 900:
        raise ValueError("lease_seconds must be between 5 and 900")
    if limit < 1 or limit > 500:
        raise ValueError("limit must be between 1 and 500")

    current_time = now or datetime.now(timezone.utc)
    lease_until = current_time + timedelta(seconds=lease_seconds)
    rows = list(session.execute(
        "SELECT due_at,tenant_id,campaign_id,dispatch_id,attempt_count,error_code "
        "FROM campaign_dispatch_retry_by_shard WHERE shard=%s AND due_at <= %s LIMIT %s",
        (shard, current_time, limit),
    ))
    claimed: list[dict[str, Any]] = []
    for row in rows:
        key = (shard, row.due_at, row.tenant_id, row.dispatch_id)
        insert = session.execute(
            "INSERT INTO campaign_dispatch_retry_claims_by_shard "
            "(shard,due_at,tenant_id,dispatch_id,worker_id,lease_until,claimed_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
            (*key, worker_id, lease_until, current_time),
        ).one()
        applied = bool(getattr(insert, "applied", False))
        if not applied:
            existing = session.execute(
                "SELECT worker_id,lease_until FROM campaign_dispatch_retry_claims_by_shard "
                "WHERE shard=%s AND due_at=%s AND tenant_id=%s AND dispatch_id=%s",
                key,
            ).one()
            if not existing or not existing.lease_until or _retry_utc(existing.lease_until) > current_time:
                continue
            takeover = session.execute(
                "UPDATE campaign_dispatch_retry_claims_by_shard "
                "SET worker_id=%s,lease_until=%s,claimed_at=%s "
                "WHERE shard=%s AND due_at=%s AND tenant_id=%s AND dispatch_id=%s "
                "IF lease_until=%s",
                (worker_id, lease_until, current_time, *key, existing.lease_until),
            ).one()
            applied = bool(getattr(takeover, "applied", False))
        if applied:
            claimed.append({
                "shard": shard,
                "due_at": row.due_at,
                "tenant_id": row.tenant_id,
                "campaign_id": row.campaign_id,
                "dispatch_id": row.dispatch_id,
                "attempt_count": row.attempt_count,
                "error_code": row.error_code,
                "worker_id": worker_id,
                "lease_until": lease_until,
            })
    return claimed


def release_dispatch_retry_claim(
    session: Any,
    shard: int,
    due_at: datetime,
    tenant_id: UUID,
    dispatch_id: UUID,
    worker_id: str,
) -> bool:
    """Release only the claim owned by this worker; never clear another lease."""
    result = session.execute(
        "DELETE FROM campaign_dispatch_retry_claims_by_shard "
        "WHERE shard=%s AND due_at=%s AND tenant_id=%s AND dispatch_id=%s IF worker_id=%s",
        (shard, due_at, tenant_id, dispatch_id, worker_id),
    ).one()
    return bool(getattr(result, "applied", False))


def complete_dispatch_retry(
    session: Any,
    shard: int,
    due_at: datetime,
    tenant_id: UUID,
    dispatch_id: UUID,
    worker_id: str,
    now: datetime | None = None,
) -> bool:
    """Remove a retry row only after renewing and verifying its lease ownership."""
    current_time = now or datetime.now(timezone.utc)
    key = (shard, due_at, tenant_id, dispatch_id)
    claim = session.execute(
        "SELECT worker_id,lease_until FROM campaign_dispatch_retry_claims_by_shard "
        "WHERE shard=%s AND due_at=%s AND tenant_id=%s AND dispatch_id=%s",
        key,
    ).one()
    if not claim or claim.worker_id != worker_id or not claim.lease_until or _retry_utc(claim.lease_until) <= current_time:
        return False
    # Extend the lease before deleting the queue row. If this process crashes,
    # another worker can reclaim it after this bounded extension expires.
    extended_until = current_time + timedelta(seconds=900)
    renewed = session.execute(
        "UPDATE campaign_dispatch_retry_claims_by_shard SET lease_until=%s "
        "WHERE shard=%s AND due_at=%s AND tenant_id=%s AND dispatch_id=%s "
        "IF worker_id=%s AND lease_until=%s",
        (extended_until, *key, worker_id, claim.lease_until),
    ).one()
    if not bool(getattr(renewed, "applied", False)):
        return False
    session.execute(
        "DELETE FROM campaign_dispatch_retry_by_shard "
        "WHERE shard=%s AND due_at=%s AND tenant_id=%s AND dispatch_id=%s",
        key,
    )
    return release_dispatch_retry_claim(
        session, shard, due_at, tenant_id, dispatch_id, worker_id
    )


def renew_dispatch_retry_claim(
    session: Any,
    shard: int,
    due_at: datetime,
    tenant_id: UUID,
    dispatch_id: UUID,
    worker_id: str,
    now: datetime | None = None,
    lease_seconds: int = RETRY_LEASE_SECONDS,
) -> bool:
    """Extend a live lease only while the caller still owns it."""
    if lease_seconds < 5 or lease_seconds > 900:
        raise ValueError("lease_seconds must be between 5 and 900")
    current_time = now or datetime.now(timezone.utc)
    key = (shard, due_at, tenant_id, dispatch_id)
    existing = session.execute(
        "SELECT worker_id,lease_until FROM campaign_dispatch_retry_claims_by_shard "
        "WHERE shard=%s AND due_at=%s AND tenant_id=%s AND dispatch_id=%s",
        key,
    ).one()
    if (
        not existing
        or existing.worker_id != worker_id
        or not existing.lease_until
        or _retry_utc(existing.lease_until) <= current_time
    ):
        return False
    renewed_until = current_time + timedelta(seconds=lease_seconds)
    result = session.execute(
        "UPDATE campaign_dispatch_retry_claims_by_shard SET lease_until=%s "
        "WHERE shard=%s AND due_at=%s AND tenant_id=%s AND dispatch_id=%s "
        "IF worker_id=%s AND lease_until=%s",
        (renewed_until, *key, worker_id, existing.lease_until),
    ).one()
    return bool(getattr(result, "applied", False))
