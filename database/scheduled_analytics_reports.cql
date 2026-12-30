-- Apply to existing VYTRON Cassandra installations.

-- Owner-configured scheduled analytics report delivery.
CREATE TABLE IF NOT EXISTS vytron.analytics_report_schedules_by_tenant (
  tenant_id uuid,
  report_id uuid,
  name text,
  report_type text,
  frequency text,
  timezone text,
  local_time text,
  weekday int,
  month_day int,
  recipients_json text,
  enabled boolean,
  next_run_at timestamp,
  created_by uuid,
  updated_at timestamp,
  last_run_at timestamp,
  last_status text,
  PRIMARY KEY ((tenant_id), report_id)
);
CREATE TABLE IF NOT EXISTS vytron.analytics_report_schedule_due_by_shard (
  shard int,
  next_run_at timestamp,
  report_id uuid,
  tenant_id uuid,
  scheduled_for timestamp,
  attempts int,
  PRIMARY KEY ((shard), next_run_at, report_id)
) WITH CLUSTERING ORDER BY (next_run_at ASC, report_id ASC);
