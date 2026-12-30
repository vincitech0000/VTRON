-- Apply to existing VYTRON Cassandra installations after scheduled_analytics_reports.cql.

-- One durable row per scheduled report attempt. Month partitioning bounds history reads.
CREATE TABLE IF NOT EXISTS vytron.analytics_report_runs_by_tenant_month (
  tenant_id uuid,
  run_month date,
  started_at timestamp,
  run_id uuid,
  report_id uuid,
  report_name text,
  report_type text,
  trigger_type text,
  scheduled_for timestamp,
  period_start date,
  period_end date,
  status text,
  attempt_count int,
  recipient_count int,
  error_code text,
  completed_at timestamp,
  actor_id uuid,
  PRIMARY KEY ((tenant_id, run_month), started_at, run_id)
) WITH CLUSTERING ORDER BY (started_at DESC, run_id ASC);

-- Append-only event trail. Deliberately excludes email addresses and raw provider errors.
CREATE TABLE IF NOT EXISTS vytron.analytics_report_delivery_audit_by_tenant_month (
  tenant_id uuid,
  event_month date,
  occurred_at timestamp,
  event_id uuid,
  run_id uuid,
  report_id uuid,
  event_type text,
  status text,
  attempt_count int,
  recipient_count int,
  error_code text,
  PRIMARY KEY ((tenant_id, event_month), occurred_at, event_id)
) WITH CLUSTERING ORDER BY (occurred_at DESC, event_id ASC);


-- Aggregate PDF report download requests. Logged when PDF generation succeeds and
-- the server begins returning the attachment; this is not a browser-save receipt.
CREATE TABLE IF NOT EXISTS vytron.analytics_report_downloads_by_tenant_month (
  tenant_id uuid,
  download_month date,
  downloaded_at timestamp,
  download_id uuid,
  report_type text,
  period_start date,
  period_end date,
  file_name text,
  file_size_bytes bigint,
  actor_id uuid,
  PRIMARY KEY ((tenant_id, download_month), downloaded_at, download_id)
) WITH CLUSTERING ORDER BY (downloaded_at DESC, download_id ASC);
