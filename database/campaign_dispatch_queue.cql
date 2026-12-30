-- Atomic idempotency reservation and outbox append.
-- Both tables share the same shard partition so a conditional batch can
-- reserve a key and append exactly one outbox event atomically.
CREATE TABLE IF NOT EXISTS vytron.campaign_dispatch_idempotency_by_shard (
  shard int, tenant_id uuid, campaign_id uuid, idempotency_key text,
  dispatch_id uuid, created_at timestamp,
  PRIMARY KEY ((shard), tenant_id, campaign_id, idempotency_key)
);

-- Keep campaign_dispatch_outbox_by_shard in the same migration; its shard
-- partition key must match the idempotency table for conditional batches.
CREATE TABLE IF NOT EXISTS vytron.campaign_dispatch_outbox_by_shard (
  shard int, created_at timestamp, event_id uuid, tenant_id uuid,
  campaign_id uuid, dispatch_id uuid, payload_json text,
  PRIMARY KEY ((shard), created_at, event_id)
) WITH CLUSTERING ORDER BY (created_at ASC);

-- Verified provider callbacks are deduplicated and appended to the shared
-- outbox in one conditional batch using the same shard partition key.
CREATE TABLE IF NOT EXISTS vytron.campaign_webhook_events_by_shard (
  shard int, tenant_id uuid, provider text, provider_event_id text,
  provider_message_id text, event_type text, occurred_at timestamp,
  received_at timestamp, payload_json text,
  PRIMARY KEY ((shard), tenant_id, provider, provider_event_id)
);
