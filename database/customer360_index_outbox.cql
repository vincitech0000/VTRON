-- Customer 360 durable secondary-index outbox and reconciliation heartbeat.
-- Apply after database/customer360.cql on existing keyspaces.
CREATE TABLE IF NOT EXISTS vytron.customer360_index_outbox_by_shard (
  shard int, created_at timestamp, event_id uuid, tenant_id uuid, contact_id uuid,
  resource_type text, resource_id uuid, action text, updated_at timestamp,
  payload_json text,
  PRIMARY KEY ((shard), created_at, event_id)
) WITH CLUSTERING ORDER BY (created_at ASC, event_id ASC);

CREATE TABLE IF NOT EXISTS vytron.customer360_index_worker_heartbeat_by_environment (
  environment_id text PRIMARY KEY, last_seen_at timestamp, last_success_at timestamp,
  last_error_code text, processed_count bigint
);
