CREATE TABLE IF NOT EXISTS vytron.campaign_delivery_event_claims_by_dispatch (
  tenant_id uuid, dispatch_id uuid, provider_event_id text,
  worker_id text, lease_token uuid, lease_until timestamp, claimed_at timestamp,
  attempts int,
  PRIMARY KEY ((tenant_id, dispatch_id), provider_event_id)
);

-- Add retry/diagnostic fields to existing event-processing rows.
ALTER TABLE vytron.campaign_delivery_event_processing_by_dispatch ADD IF NOT EXISTS attempts int;
ALTER TABLE vytron.campaign_delivery_event_processing_by_dispatch ADD IF NOT EXISTS last_error text;
ALTER TABLE vytron.campaign_delivery_event_processing_by_dispatch ADD IF NOT EXISTS received_at timestamp;
ALTER TABLE vytron.campaign_delivery_event_processing_by_dispatch ADD IF NOT EXISTS terminal boolean;
