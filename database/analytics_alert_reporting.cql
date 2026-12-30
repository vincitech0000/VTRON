-- Alert SLA configuration, event snapshots and append-only audit tables.
-- Apply after database/analytics_alert_lifecycle.cql.

ALTER TABLE vytron.analytics_alert_rules_by_tenant ADD ack_sla_seconds int;
ALTER TABLE vytron.analytics_alert_rules_by_tenant ADD resolution_sla_seconds int;

ALTER TABLE vytron.analytics_alert_events_by_tenant_month ADD ack_sla_seconds int;
ALTER TABLE vytron.analytics_alert_events_by_tenant_month ADD resolution_sla_seconds int;

CREATE TABLE IF NOT EXISTS vytron.analytics_alert_audit_by_tenant_event (
  tenant_id uuid,
  event_id uuid,
  occurred_at timestamp,
  audit_id uuid,
  rule_id uuid,
  action text,
  actor_id uuid,
  status text,
  details_json text,
  PRIMARY KEY ((tenant_id, event_id), occurred_at, audit_id)
) WITH CLUSTERING ORDER BY (occurred_at ASC, audit_id ASC);

CREATE TABLE IF NOT EXISTS vytron.analytics_alert_audit_by_tenant_month (
  tenant_id uuid,
  event_month date,
  occurred_at timestamp,
  audit_id uuid,
  event_id uuid,
  rule_id uuid,
  action text,
  actor_id uuid,
  status text,
  details_json text,
  PRIMARY KEY ((tenant_id, event_month), occurred_at, audit_id)
) WITH CLUSTERING ORDER BY (occurred_at DESC, audit_id ASC);
