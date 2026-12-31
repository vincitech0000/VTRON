-- Apply once to existing VYTRON keyspaces.
CREATE TABLE IF NOT EXISTS vytron.analytics_events_by_tenant_day (
  tenant_id uuid, metric_day date, metric text, event_id uuid,
  event_type text, resource_type text, resource_id uuid,
  occurred_at timestamp, actor_id uuid,
  PRIMARY KEY ((tenant_id, metric_day, metric), event_id)
);



-- Replaceable dirty marker per tenant/day; a dirty token prevents lost concurrent updates.
CREATE TABLE IF NOT EXISTS vytron.analytics_rollup_dirty_by_shard (
  shard int,
  tenant_id uuid,
  metric_day date,
  dirty_token uuid,
  touched_at timestamp,
  PRIMARY KEY ((shard), tenant_id, metric_day)
);

-- Full daily aggregate materialization; event ledger remains authoritative.
CREATE TABLE IF NOT EXISTS vytron.analytics_daily_rollups_by_tenant_day (
  tenant_id uuid,
  metric_day date,
  rolled_at timestamp,
  event_count bigint,
  metrics_json text,
  PRIMARY KEY ((tenant_id), metric_day)
) WITH CLUSTERING ORDER BY (metric_day DESC);

CREATE TABLE IF NOT EXISTS vytron.analytics_rollup_worker_heartbeat_by_environment (
  environment_id text PRIMARY KEY,
  worker_id text,
  last_seen_at timestamp,
  last_success_at timestamp,
  last_error_count int,
  last_rollups int,
  last_error_code text
);
