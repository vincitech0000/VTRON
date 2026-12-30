-- Incremental campaign delivery analytics projection.
-- Apply after campaign_dispatch.cql and before enabling campaign analytics.
-- Rows represent idempotent delivery-state transitions, not message payloads.
CREATE TABLE IF NOT EXISTS vytron.campaign_delivery_analytics_by_tenant_day (
  tenant_id uuid,
  metric_day date,
  channel text,
  occurred_at timestamp,
  event_id uuid,
  campaign_id uuid,
  dispatch_id uuid,
  event_type text,
  outcome text,
  reason_code text,
  PRIMARY KEY ((tenant_id, metric_day, channel), occurred_at, event_id)
) WITH CLUSTERING ORDER BY (occurred_at DESC, event_id ASC);
