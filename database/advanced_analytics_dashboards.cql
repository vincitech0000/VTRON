-- Advanced analytics dashboards and safe share links.
-- Apply after analytics_dashboard_delivery_controls.cql.

CREATE TABLE IF NOT EXISTS vytron.analytics_custom_charts_by_tenant (
  tenant_id uuid,
  chart_id uuid,
  name text,
  metric text,
  chart_type text,
  days int,
  created_by uuid,
  created_at timestamp,
  updated_at timestamp,
  PRIMARY KEY ((tenant_id), chart_id)
);

-- Public tokens are stored only as SHA-256 hashes; the raw token is returned once.
CREATE TABLE IF NOT EXISTS vytron.analytics_shared_reports_by_token (
  token_hash text PRIMARY KEY,
  tenant_id uuid,
  share_id uuid,
  download_id uuid,
  storage_key text,
  file_name text,
  created_at timestamp,
  expires_at timestamp,
  revoked boolean
);

-- Owner-visible tenant index for listing and revoking links.
CREATE TABLE IF NOT EXISTS vytron.analytics_shared_reports_by_tenant (
  tenant_id uuid,
  share_id uuid,
  download_id uuid,
  file_name text,
  created_at timestamp,
  expires_at timestamp,
  revoked boolean,
  created_by uuid,
  token_hash text,
  PRIMARY KEY ((tenant_id), share_id)
);

-- One heartbeat row per deployed report-worker environment.
CREATE TABLE IF NOT EXISTS vytron.analytics_report_worker_heartbeat_by_environment (
  environment_id text PRIMARY KEY,
  last_seen_at timestamp,
  last_success_at timestamp,
  last_error_code text,
  processed_count int,
  expired_files_count int
);
