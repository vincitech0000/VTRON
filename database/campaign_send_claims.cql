-- Lease-backed ownership for ordinary queued outbound dispatches.
-- Apply after the campaign dispatch queue tables have been created.
CREATE TABLE IF NOT EXISTS vytron.campaign_dispatch_send_claims_by_shard (
  shard int, tenant_id uuid, dispatch_id uuid,
  worker_id text, lease_token uuid, lease_until timestamp, claimed_at timestamp,
  PRIMARY KEY ((shard), tenant_id, dispatch_id)
);
