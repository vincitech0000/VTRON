-- One tenant-owned, timezone-aware send window for Campaign Studio.
CREATE TABLE IF NOT EXISTS vytron.campaign_send_windows_by_tenant (
  tenant_id uuid PRIMARY KEY,
  enabled boolean,
  timezone text,
  start_time text,
  end_time text,
  weekdays_json text,
  updated_at timestamp,
  updated_by uuid
);
