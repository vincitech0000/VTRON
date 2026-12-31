-- Additive migration for tenant-scoped local Ollama model preferences.
-- Run this once against an existing VYTRON keyspace before enabling AI model settings.
CREATE TABLE IF NOT EXISTS vytron.ai_preferences_by_tenant (
  tenant_id uuid PRIMARY KEY,
  model text,
  updated_at timestamp,
  updated_by uuid
);
