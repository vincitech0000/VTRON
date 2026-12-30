-- Multi-worker lease claims for due campaign retries.
-- Apply after database/campaign_delivery_state.cql.
CREATE TABLE IF NOT EXISTS vytron.campaign_dispatch_retry_claims_by_shard (
  shard int, due_at timestamp, tenant_id uuid, dispatch_id uuid,
  worker_id text, lease_until timestamp, claimed_at timestamp,
  PRIMARY KEY ((shard), due_at, tenant_id, dispatch_id)
);
