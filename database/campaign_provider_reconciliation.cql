-- Audit trail for operator and signed-provider resolution of ambiguous sends.
-- Apply after campaign_provider_attempts.cql and campaign_delivery_state.cql.
CREATE TABLE IF NOT EXISTS vytron.campaign_provider_reconciliation_audit_by_dispatch (
  tenant_id uuid,
  dispatch_id uuid,
  audit_id uuid,
  attempt_number int,
  actor_user_id uuid,
  action text,
  before_state text,
  after_state text,
  provider text,
  provider_message_id text,
  evidence_type text,
  evidence_reference text,
  evidence_note text,
  provider_event_id text,
  created_at timestamp,
  PRIMARY KEY ((tenant_id, dispatch_id), audit_id)
) WITH CLUSTERING ORDER BY (audit_id DESC);
