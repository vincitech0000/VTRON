from datetime import datetime
from uuid import NAMESPACE_URL, UUID, uuid5


def record_analytics_event(session, tenant_id: UUID, metric: str, event_type: str,
                          resource_type: str, resource_id: UUID,
                          occurred_at: datetime, actor_id: UUID | None = None):
    """Insert a deterministic, tenant/day-scoped event; retries are idempotent."""
    event_key = f"{tenant_id}:{metric}:{resource_type}:{resource_id}:{occurred_at.isoformat()}"
    event_id = uuid5(NAMESPACE_URL, event_key)
    session.execute(
        "INSERT INTO analytics_events_by_tenant_day "
        "(tenant_id,metric_day,metric,event_id,event_type,resource_type,resource_id,occurred_at,actor_id) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
        (tenant_id, occurred_at.date(), metric, event_id, event_type, resource_type, resource_id, occurred_at, actor_id),
    )
    return event_id
