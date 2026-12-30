-- Tenant-scoped analytics alert rules, deduplication state and event history.
-- Apply after advanced_analytics_dashboards.cql.

CREATE TABLE IF NOT EXISTS vytron.analytics_alert_rules_by_tenant (
  tenant_id uuid,
  rule_id uuid,
  name text,
  alert_type text,
  config_json text,
  enabled boolean,
  cooldown_seconds int,
  created_by uuid,
  created_at timestamp,
  updated_at timestamp,
  PRIMARY KEY ((tenant_id), rule_id)
);

-- Sharded discovery index for the single analytics report worker.
CREATE TABLE IF NOT EXISTS vytron.analytics_alert_rule_tenants_by_shard (
  shard int,
  tenant_id uuid,
  updated_at timestamp,
  PRIMARY KEY ((shard), tenant_id)
);

-- Per-rule fingerprint cooldown. One worker replica per environment is required.
CREATE TABLE IF NOT EXISTS vytron.analytics_alert_dedup_by_tenant_rule (
  tenant_id uuid,
  rule_id uuid,
  fingerprint text,
  last_triggered_at timestamp,
  PRIMARY KEY ((tenant_id, rule_id), fingerprint)
);

-- Month-partitioned alert history for bounded owner dashboard reads.
CREATE TABLE IF NOT EXISTS vytron.analytics_alert_events_by_tenant_month (
  tenant_id uuid,
  event_month date,
  occurred_at timestamp,
  event_id uuid,
  rule_id uuid,
  rule_name text,
  alert_type text,
  severity text,
  title text,
  body text,
  fingerprint text,
  observed_value text,
  threshold_value text,
  delivery_channels text,
  PRIMARY KEY ((tenant_id, event_month), occurred_at, event_id)
) WITH CLUSTERING ORDER BY (occurred_at DESC, event_id ASC);

-- Prevent repeated rolling-baseline scans and duplicate anomaly notices throughout one UTC day.
CREATE TABLE IF NOT EXISTS vytron.analytics_alert_anomaly_evaluations_by_tenant_day (
  tenant_id uuid,
  evaluation_day date,
  evaluated_at timestamp,
  PRIMARY KEY ((tenant_id), evaluation_day)
);
