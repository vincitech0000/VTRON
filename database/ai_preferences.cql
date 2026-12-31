-- Additive migration for tenant-scoped local Ollama model preferences.
-- Run this once against an existing VYTRON keyspace before enabling AI model settings.
CREATE TABLE IF NOT EXISTS vytron.ai_preferences_by_tenant (
  tenant_id uuid PRIMARY KEY,
  model text,
  updated_at timestamp,
  updated_by uuid
);


-- Metadata-only AI suggestion audit. No prompt or generated reply content is stored.
CREATE TABLE IF NOT EXISTS vytron.ai_reply_suggestion_audit_by_tenant_day (
  tenant_id uuid,
  event_day date,
  created_at timestamp,
  event_id uuid,
  conversation_id uuid,
  actor_id uuid,
  model text,
  redacted boolean,
  status text,
  rating text,
  feedback_at timestamp,
  PRIMARY KEY ((tenant_id,event_day), created_at, event_id)
) WITH CLUSTERING ORDER BY (created_at DESC, event_id ASC);
