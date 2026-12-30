-- Tenant-scoped campaign provider configuration.
-- Stores only external secret references; never store provider tokens here.
CREATE TABLE IF NOT EXISTS vytron.campaign_provider_config_by_tenant (
  tenant_id uuid, channel text, provider text, credential_ref text,
  enabled boolean, updated_by uuid, updated_at timestamp,
  PRIMARY KEY ((tenant_id), channel)
);
