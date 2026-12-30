-- Apply once to existing VYTRON keyspaces.
CREATE TABLE IF NOT EXISTS vytron.analytics_events_by_tenant_day (
  tenant_id uuid, metric_day date, metric text, event_id uuid,
  event_type text, resource_type text, resource_id uuid,
  occurred_at timestamp, actor_id uuid,
  PRIMARY KEY ((tenant_id, metric_day, metric), event_id)
);
