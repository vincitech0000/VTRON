"""Provider-neutral campaign dispatch safety primitives.

This module deliberately does not send messages. It provides deterministic
recipient idempotency, dispatch-time consent/template checks, and a fail-closed
provider configuration gate for the future dispatcher.
"""
import hashlib
import os
from dataclasses import dataclass
from typing import Any
from uuid import UUID


SUPPORTED_CHANNELS = {"whatsapp", "telegram", "email", "sms"}
DISPATCH_STATUSES = {
    "queued", "sending", "sent", "delivered", "failed", "suppressed"
}


class DispatchBlocked(Exception):
    """A dispatch cannot proceed safely."""


@dataclass(frozen=True)
class DispatchEligibility:
    eligible: bool
    reason: str | None = None
    template_id: UUID | None = None


def recipient_idempotency_key(
    tenant_id: UUID, campaign_id: UUID, contact_id: UUID, channel: str
) -> str:
    """Stable key for one recipient/channel within one campaign."""
    if channel not in SUPPORTED_CHANNELS:
        raise ValueError("Unsupported campaign channel")
    raw = f"vytron:v1:{tenant_id}:{campaign_id}:{contact_id}:{channel}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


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
    """Return provider name only when explicitly enabled; otherwise fail closed.

    Credentials are expected to be injected as secrets by deployment. This
    function never reads or returns credential values.
    """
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
