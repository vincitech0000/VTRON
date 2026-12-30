-- Advanced analytics reporting: owner-managed dashboard layout.
CREATE TABLE IF NOT EXISTS vytron.analytics_dashboard_preferences_by_tenant (
  tenant_id uuid PRIMARY KEY,
  widgets_json text,
  updated_by uuid,
  updated_at timestamp
);
