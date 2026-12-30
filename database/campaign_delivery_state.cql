-- Provider message correlation and replay-safe delivery event processing.
-- Apply after campaign_dispatch.cql and campaign_dispatch_queue.cql.
CREATE TABLE IF NOT EXISTS vytron.provider_message_dispatch_by_provider (
  tenant_id uuid, provider text, provider_message_id text,
  dispatch_id uuid, campaign_id uuid, created_at timestamp,
  PRIMARY KEY ((tenant_id, provider), provider_message_id)
);

CREATE TABLE IF NOT EXISTS vytron.campaign_delivery_event_processing_by_dispatch (
  tenant_id uuid, dispatch_id uuid, provider_event_id text,
  provider text, event_type text, occurred_at timestamp, processed boolean,
  PRIMARY KEY ((tenant_id, dispatch_id), provider_event_id)
);

-- Due-time index for capped exponential retries of transient provider failures.
CREATE TABLE IF NOT EXISTS vytron.campaign_dispatch_retry_by_shard (
  shard int, due_at timestamp, tenant_id uuid, campaign_id uuid,
  dispatch_id uuid, attempt_count int, error_code text, created_at timestamp,
  PRIMARY KEY ((shard), due_at, tenant_id, dispatch_id)
) WITH CLUSTERING ORDER BY (due_at ASC);


-- Pending callback claims and persistent attempt diagnostics.
CREATE TABLE IF NOT EXISTS vytron.campaign_delivery_event_claims_by_dispatch (
  tenant_id uuid, dispatch_id uuid, provider_event_id text,
  worker_id text, lease_token uuid, lease_until timestamp, claimed_at timestamp,
  attempts int,
  PRIMARY KEY ((tenant_id, dispatch_id), provider_event_id)
);
ALTER TABLE vytron.campaign_delivery_event_processing_by_dispatch ADD IF NOT EXISTS attempts int;
ALTER TABLE vytron.campaign_delivery_event_processing_by_dispatch ADD IF NOT EXISTS last_error text;

ALTER TABLE vytron.campaign_delivery_event_processing_by_dispatch ADD IF NOT EXISTS received_at timestamp;
ALTER TABLE vytron.campaign_delivery_event_processing_by_dispatch ADD IF NOT EXISTS terminal boolean;
