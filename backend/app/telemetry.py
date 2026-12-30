import logging
from datetime import datetime, timezone
from uuid import NAMESPACE_URL, UUID, uuid5

log = logging.getLogger("vytron.telemetry")

CAMPAIGN_ANALYTICS_CHANNELS = {"whatsapp", "telegram", "email", "sms"}
CAMPAIGN_ANALYTICS_OUTCOMES = {
    "queued", "sent", "delivered", "failed", "suppressed",
}


def record_analytics_event(session, tenant_id: UUID, metric: str, event_type: str,
                          resource_type: str, resource_id: UUID,
                          occurred_at: datetime, actor_id: UUID | None = None):
    """Insert a deterministic, tenant/day-scoped event; retries are idempotent."""
    event_key = f"{tenant_id}:{metric}:{event_type}:{resource_type}:{resource_id}:{occurred_at.isoformat()}"
    event_id = uuid5(NAMESPACE_URL, event_key)
    session.execute(
        "INSERT INTO analytics_events_by_tenant_day "
        "(tenant_id,metric_day,metric,event_id,event_type,resource_type,resource_id,occurred_at,actor_id) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
        (tenant_id, occurred_at.date(), metric, event_id, event_type, resource_type, resource_id, occurred_at, actor_id),
    )
    return event_id


def campaign_failure_reason_code(reason: str | None) -> str:
    """Reduce provider error text to a bounded, non-sensitive analytics category."""
    value = str(reason or "").casefold()
    if any(token in value for token in ("rate limit", "rate_limited", "too many requests", "http 429")):
        return "rate_limited"
    if any(token in value for token in ("timeout", "timed out", "temporarily unavailable", "connection reset", "network")):
        return "transient_provider_error"
    if any(token in value for token in ("invalid recipient", "mailbox not found", "unknown address", "invalid number", "not a valid")):
        return "invalid_recipient"
    if any(token in value for token in ("rejected", "blocked", "policy", "spam", "prohibited")):
        return "provider_rejected"
    if any(token in value for token in ("consent", "opt out", "opt-out", "unsubscribed")):
        return "consent_not_granted"
    if any(token in value for token in ("template", "content rejected", "message format")):
        return "template_issue"
    return "other"


def record_campaign_delivery_event(
    session,
    tenant_id: UUID,
    campaign_id: UUID,
    dispatch_id: UUID,
    channel: str,
    outcome: str,
    occurred_at: datetime,
    reason: str | None = None,
) -> UUID | None:
    """Best-effort, idempotent delivery transition projection for campaign analytics.

    Analytics storage is deliberately non-critical: a missing incremental
    migration or a telemetry write failure must never block message delivery
    or verified provider callback processing.
    """
    normalized_channel = str(channel or "").casefold()
    normalized_outcome = str(outcome or "").casefold()
    if normalized_channel not in CAMPAIGN_ANALYTICS_CHANNELS:
        return None
    if normalized_outcome not in CAMPAIGN_ANALYTICS_OUTCOMES:
        return None

    timestamp = (
        occurred_at.replace(tzinfo=timezone.utc)
        if occurred_at.tzinfo is None
        else occurred_at.astimezone(timezone.utc)
    )
    event_type = f"campaign.dispatch.{normalized_outcome}"
    reason_code = campaign_failure_reason_code(reason) if normalized_outcome == "failed" else None
    event_key = (
        f"{tenant_id}:{campaign_id}:{dispatch_id}:{normalized_channel}:"
        f"{event_type}:{timestamp.isoformat()}:{reason_code or ''}"
    )
    event_id = uuid5(NAMESPACE_URL, event_key)
    try:
        session.execute(
            "INSERT INTO campaign_delivery_analytics_by_tenant_day "
            "(tenant_id,metric_day,channel,occurred_at,event_id,campaign_id,dispatch_id,event_type,outcome,reason_code) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
            (
                tenant_id, timestamp.date(), normalized_channel, timestamp,
                event_id, campaign_id, dispatch_id, event_type,
                normalized_outcome, reason_code,
            ),
        )
    except Exception:
        log.warning(
            "Campaign analytics event could not be recorded; delivery processing will continue",
            exc_info=True,
        )
    return event_id
