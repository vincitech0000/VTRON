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
