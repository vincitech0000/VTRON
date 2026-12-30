-- Apply once to existing VYTRON keyspaces before enabling campaign dispatch.
-- These tables record intent and delivery state; they do not send messages.
CREATE TABLE IF NOT EXISTS vytron.campaign_dispatch_by_campaign (
  tenant_id uuid, campaign_id uuid, dispatch_id uuid, contact_id uuid,
  channel text, idempotency_key text, status text, attempt_count int,
  provider text, provider_message_id text, last_error text,
  queued_at timestamp, updated_at timestamp, sent_at timestamp,
  delivered_at timestamp, failed_at timestamp, suppressed_at timestamp,
  PRIMARY KEY ((tenant_id, campaign_id), dispatch_id)
);

CREATE TABLE IF NOT EXISTS vytron.campaign_dispatch_by_id (
  tenant_id uuid, dispatch_id uuid, campaign_id uuid, contact_id uuid,
  channel text, idempotency_key text, status text, attempt_count int,
  provider text, provider_message_id text, last_error text,
  queued_at timestamp, updated_at timestamp, sent_at timestamp,
  delivered_at timestamp, failed_at timestamp, suppressed_at timestamp,
  PRIMARY KEY ((tenant_id), dispatch_id)
);

CREATE TABLE IF NOT EXISTS vytron.campaign_dispatch_idempotency (
  tenant_id uuid, idempotency_key text, dispatch_id uuid,
  campaign_id uuid, contact_id uuid, created_at timestamp,
  PRIMARY KEY ((tenant_id), idempotency_key)
);

CREATE TABLE IF NOT EXISTS vytron.campaign_delivery_events_by_dispatch (
  tenant_id uuid, dispatch_id uuid, event_id timeuuid, event_type text,
  provider text, provider_event_id text, payload_json text, occurred_at timestamp,
  PRIMARY KEY ((tenant_id, dispatch_id), event_id)
) WITH CLUSTERING ORDER BY (event_id DESC);

CREATE TABLE IF NOT EXISTS vytron.campaign_dispatch_outbox_by_shard (
  shard int, created_at timestamp, event_id uuid, tenant_id uuid,
  campaign_id uuid, dispatch_id uuid, payload_json text,
  PRIMARY KEY ((shard), created_at, event_id)
) WITH CLUSTERING ORDER BY (created_at ASC);
