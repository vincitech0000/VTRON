-- Alert recipients, acknowledgement/resolution metadata and durable escalation scheduling.
-- Apply after database/analytics_alerts.cql.

ALTER TABLE vytron.analytics_alert_rules_by_tenant ADD notification_user_ids_json text;
ALTER TABLE vytron.analytics_alert_rules_by_tenant ADD escalation_after_seconds int;
ALTER TABLE vytron.analytics_alert_rules_by_tenant ADD escalation_user_ids_json text;

ALTER TABLE vytron.analytics_alert_events_by_tenant_month ADD status text;
ALTER TABLE vytron.analytics_alert_events_by_tenant_month ADD acknowledged_by uuid;
ALTER TABLE vytron.analytics_alert_events_by_tenant_month ADD acknowledged_at timestamp;
ALTER TABLE vytron.analytics_alert_events_by_tenant_month ADD resolved_by uuid;
ALTER TABLE vytron.analytics_alert_events_by_tenant_month ADD resolved_at timestamp;
ALTER TABLE vytron.analytics_alert_events_by_tenant_month ADD escalation_at timestamp;
ALTER TABLE vytron.analytics_alert_events_by_tenant_month ADD escalation_recipients_json text;
ALTER TABLE vytron.analytics_alert_events_by_tenant_month ADD escalated_at timestamp;
ALTER TABLE vytron.analytics_alert_events_by_tenant_month ADD escalation_channels text;

-- Direct tenant-scoped event lookup avoids scanning month partitions for state changes.
CREATE TABLE IF NOT EXISTS vytron.analytics_alert_event_lookup_by_tenant (
  tenant_id uuid,
  event_id uuid,
  event_month date,
  occurred_at timestamp,
  PRIMARY KEY ((tenant_id), event_id)
);

-- Durable time-ordered due queue; worker checks only due rows per shard.
CREATE TABLE IF NOT EXISTS vytron.analytics_alert_escalations_by_shard (
  shard int,
  escalation_at timestamp,
  event_id uuid,
  tenant_id uuid,
  event_month date,
  occurred_at timestamp,
  PRIMARY KEY ((shard), escalation_at, event_id)
) WITH CLUSTERING ORDER BY (escalation_at ASC, event_id ASC);
