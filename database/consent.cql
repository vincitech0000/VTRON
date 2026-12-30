-- Apply once to existing VYTRON keyspaces.
CREATE TABLE IF NOT EXISTS vytron.contact_channel_consent_by_contact (
  tenant_id uuid, contact_id uuid, channel text, consent_status text,
  source text, captured_at timestamp, revoked_at timestamp, updated_at timestamp,
  PRIMARY KEY ((tenant_id, contact_id), channel)
);
