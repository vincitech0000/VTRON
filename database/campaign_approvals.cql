-- Tenant-scoped campaign approval state and immutable decision history.
CREATE TABLE IF NOT EXISTS vytron.campaign_approval_by_campaign (
  tenant_id uuid,
  campaign_id uuid,
  approval_status text,
  requested_by uuid,
  requested_at timestamp,
  approved_by uuid,
  approved_at timestamp,
  decision_note text,
  PRIMARY KEY ((tenant_id), campaign_id)
);

CREATE TABLE IF NOT EXISTS vytron.campaign_approval_events_by_tenant (
  tenant_id uuid,
  campaign_id uuid,
  created_at timestamp,
  event_id uuid,
  actor_id uuid,
  action text,
  note text,
  PRIMARY KEY ((tenant_id,campaign_id), created_at, event_id)
) WITH CLUSTERING ORDER BY (created_at DESC, event_id ASC);
