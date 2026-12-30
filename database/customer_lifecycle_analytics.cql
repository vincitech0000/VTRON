-- Customer Lifecycle Analytics projection.
-- Apply after database/schema.cql to existing VYTRON installations.
-- Event rows contain IDs, coarse lifecycle stages and segment IDs only.
-- No customer message bodies, emails, phone numbers or provider errors are stored.
CREATE TABLE IF NOT EXISTS vytron.customer_lifecycle_events_by_tenant_month (
  tenant_id uuid,
  event_month date,
  event_type text,
  event_id uuid,
  occurred_at timestamp,
  contact_id uuid,
  cohort_month date,
  resource_type text,
  resource_id uuid,
  segment_ids set<uuid>,
  PRIMARY KEY ((tenant_id, event_month, event_type), event_id)
);
