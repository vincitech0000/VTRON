-- Durable provider idempotency replay windows for outbound campaign dispatches.
-- Apply after database/campaign_send_claims.cql.
CREATE TABLE IF NOT EXISTS vytron.campaign_provider_idempotency_windows_by_dispatch (
  tenant_id uuid, dispatch_id uuid, provider text, idempotency_key text,
  first_attempt_at timestamp, window_seconds int,
  PRIMARY KEY ((tenant_id, dispatch_id))
);
