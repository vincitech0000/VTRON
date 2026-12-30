-- Owner-controlled dead-letter replay. Apply after campaign_delivery_reconciliation.cql.
-- Existing processing rows keep their terminal state until an owner queues a replay.
ALTER TABLE vytron.campaign_delivery_event_processing_by_dispatch ADD IF NOT EXISTS payload_json text;
ALTER TABLE vytron.campaign_delivery_event_processing_by_dispatch ADD IF NOT EXISTS replay_count int;
ALTER TABLE vytron.campaign_delivery_event_processing_by_dispatch ADD IF NOT EXISTS last_replayed_at timestamp;

-- Sharded durable work queue. Claims expire and are recovered after worker restarts.
CREATE TABLE IF NOT EXISTS vytron.campaign_delivery_replay_requests_by_shard (
  shard int, replay_id timeuuid, tenant_id uuid, campaign_id uuid, dispatch_id uuid,
  provider_event_id text, payload_json text, requested_by uuid, reason text,
  requested_at timestamp, worker_id text, lease_token uuid, lease_until timestamp,
  attempts int, last_error text,
  PRIMARY KEY ((shard), replay_id)
) WITH CLUSTERING ORDER BY (replay_id ASC);

-- Tenant/dispatch-partitioned audit trail for owner replay requests.
CREATE TABLE IF NOT EXISTS vytron.campaign_delivery_replay_history_by_dispatch (
  tenant_id uuid, dispatch_id uuid, replay_id timeuuid, provider_event_id text,
  requested_by uuid, reason text, requested_at timestamp, status text,
  completed_at timestamp, outcome text, last_error text,
  PRIMARY KEY ((tenant_id, dispatch_id), replay_id)
) WITH CLUSTERING ORDER BY (replay_id DESC);
