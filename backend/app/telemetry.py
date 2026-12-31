import json
import logging
from datetime import datetime, timezone
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

log = logging.getLogger("vytron.telemetry")

CAMPAIGN_ANALYTICS_CHANNELS = {"whatsapp", "telegram", "email", "sms"}
CAMPAIGN_ANALYTICS_OUTCOMES = {
    "queued", "sent", "delivered", "failed", "suppressed",
}


def record_analytics_event(session, tenant_id: UUID, metric: str, event_type: str,
                          resource_type: str, resource_id: UUID,
                          occurred_at: datetime, actor_id: UUID | None = None):
    """Insert a deterministic, tenant/day-scoped event; retries are idempotent."""
    event_key = f"{tenant_id}:{metric}:{resource_type}:{resource_id}:{occurred_at.isoformat()}"
    event_id = uuid5(NAMESPACE_URL, event_key)
    timestamp = (
        occurred_at.replace(tzinfo=timezone.utc)
        if occurred_at.tzinfo is None
        else occurred_at.astimezone(timezone.utc)
    )
    metric_day = timestamp.date()
    session.execute(
        "INSERT INTO analytics_events_by_tenant_day "
        "(tenant_id,metric_day,metric,event_id,event_type,resource_type,resource_id,occurred_at,actor_id) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
        (tenant_id, metric_day, metric, event_id, event_type, resource_type, resource_id, timestamp, actor_id),
    )
    # A single replaceable dirty marker per tenant/day. The worker removes it
    # with IF dirty_token=<observed token>, protecting concurrent ledger writes.
    session.execute(
        "INSERT INTO analytics_rollup_dirty_by_shard "
        "(shard,tenant_id,metric_day,dirty_token,touched_at) VALUES (%s,%s,%s,%s,%s)",
        (tenant_id.int % 16,tenant_id,metric_day,uuid4(),datetime.now(timezone.utc)),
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
    if any(token in value for token in ("template", "content rejected", "message format")):
        return "template_issue"
    if any(token in value for token in ("consent", "opt out", "opt-out", "unsubscribed")):
        return "consent_not_granted"
    if any(token in value for token in ("rejected", "blocked", "policy", "spam", "prohibited")):
        return "provider_rejected"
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


CUSTOMER_LIFECYCLE_EVENT_TYPES = {
    "contact_created",
    "conversation_started",
    "deal_created",
    "deal_won",
    "message_received",
    "message_sent",
}
CUSTOMER_LIFECYCLE_SEGMENT_SCAN_LIMIT = 200


def _month_start(value: datetime):
    return value.date().replace(day=1)


def record_customer_lifecycle_event(
    session,
    tenant_id: UUID,
    contact_id: UUID | None,
    event_type: str,
    resource_type: str,
    resource_id: UUID,
    occurred_at: datetime,
    contact_data=None,
):
    """Write a tenant/month-partitioned lifecycle fact with event-time segment membership.

    No message body, address, phone or provider error text is copied to the
    analytics projection. Segment membership is a snapshot at event time.
    """
    normalized_event = str(event_type or "").casefold()
    if normalized_event not in CUSTOMER_LIFECYCLE_EVENT_TYPES or contact_id is None:
        return None

    timestamp = (
        occurred_at.replace(tzinfo=timezone.utc)
        if occurred_at.tzinfo is None
        else occurred_at.astimezone(timezone.utc)
    )
    try:
        if contact_data is None:
            contact_data = session.execute(
                "SELECT contact_id,status,email,phone,tags,created_at "
                "FROM contacts_by_tenant WHERE tenant_id=%s AND contact_id=%s",
                (tenant_id, contact_id),
            ).one()
        if not contact_data:
            return None

        def field(name, default=None):
            if isinstance(contact_data, dict):
                return contact_data.get(name, default)
            return getattr(contact_data, name, default)

        created_at = field("created_at") or timestamp
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        else:
            created_at = created_at.astimezone(timezone.utc)
        cohort_month = _month_start(created_at)
        segment_ids = set()
        try:
            from .segments import _matches

            segment_rows = session.execute(
                "SELECT segment_id,definition_json FROM segments_by_tenant "
                "WHERE tenant_id=%s LIMIT %s",
                (tenant_id, CUSTOMER_LIFECYCLE_SEGMENT_SCAN_LIMIT),
            )
            contact_view = {
                "status": field("status"),
                "email": field("email"),
                "phone": field("phone"),
                "tags": field("tags") or set(),
            }
            for segment in segment_rows:
                try:
                    definition = json.loads(segment.definition_json or "{}")
                    if _matches(type("ContactView", (), contact_view)(), definition):
                        segment_ids.add(segment.segment_id)
                except (TypeError, ValueError, KeyError):
                    continue
        except Exception:
            log.warning(
                "Could not snapshot customer segment membership for lifecycle analytics",
                exc_info=True,
            )

        event_key = (
            f"{tenant_id}:{contact_id}:{normalized_event}:{resource_type}:"
            f"{resource_id}:{timestamp.isoformat()}"
        )
        event_id = uuid5(NAMESPACE_URL, event_key)
        session.execute(
            "INSERT INTO customer_lifecycle_events_by_tenant_month "
            "(tenant_id,event_month,event_type,event_id,occurred_at,contact_id,cohort_month,"
            "resource_type,resource_id,segment_ids) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
            (
                tenant_id, _month_start(timestamp), normalized_event, event_id,
                timestamp, contact_id, cohort_month, resource_type, resource_id,
                segment_ids,
            ),
        )
        return event_id
    except Exception:
        log.warning(
            "Customer lifecycle analytics event could not be recorded; primary operation will continue",
            exc_info=True,
        )
        return None
