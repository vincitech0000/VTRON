-- Apply to existing VYTRON Cassandra installations.
-- Run after scheduled_analytics_reports.cql and analytics_report_history.cql.

-- Dashboard saved default range and ordered widget list.
ALTER TABLE vytron.analytics_dashboard_preferences_by_tenant ADD default_days int;

-- Owner-defined bounded retry policy for scheduled report deliveries.
ALTER TABLE vytron.analytics_report_schedules_by_tenant ADD max_attempts int;
ALTER TABLE vytron.analytics_report_schedules_by_tenant ADD retry_delay_seconds int;

-- Identify immediate/manual schedule runs separately from normal cadence rows.
ALTER TABLE vytron.analytics_report_schedule_due_by_shard ADD trigger_type text;

-- Archived artifact metadata and retention lookup.
ALTER TABLE vytron.analytics_report_downloads_by_tenant_month ADD storage_key text;
ALTER TABLE vytron.analytics_report_downloads_by_tenant_month ADD expires_at timestamp;

CREATE TABLE IF NOT EXISTS vytron.analytics_report_downloads_by_id (
  tenant_id uuid, download_id uuid, download_month date, downloaded_at timestamp,
  report_type text, period_start date, period_end date, file_name text,
  file_size_bytes bigint, actor_id uuid, storage_key text, expires_at timestamp,
  PRIMARY KEY ((tenant_id), download_id)
);
CREATE TABLE IF NOT EXISTS vytron.analytics_report_expired_files_by_shard (
  shard int, expires_at timestamp, tenant_id uuid, download_id uuid,
  download_month date, downloaded_at timestamp, storage_key text,
  PRIMARY KEY ((shard), expires_at, download_id)
) WITH CLUSTERING ORDER BY (expires_at ASC, download_id ASC);
CREATE TABLE IF NOT EXISTS vytron.analytics_report_retention_by_tenant (
  tenant_id uuid PRIMARY KEY, retention_days int, updated_by uuid, updated_at timestamp
);
