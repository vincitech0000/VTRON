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


-- Tenant-owned internal knowledge used only when explicitly enabled by the agent.
CREATE TABLE IF NOT EXISTS vytron.ai_knowledge_documents_by_tenant (
  tenant_id uuid,
  document_id uuid,
  title text,
  body text,
  tags_json text,
  status text,
  created_by uuid,
  created_at timestamp,
  updated_by uuid,
  updated_at timestamp,
  PRIMARY KEY ((tenant_id), document_id)
);


-- Transient Customer 360 summary audit: metadata only, never the generated summary text.
CREATE TABLE IF NOT EXISTS vytron.ai_contact_summary_audit_by_tenant_day (
  tenant_id uuid,
  event_day date,
  created_at timestamp,
  event_id uuid,
  contact_id uuid,
  actor_id uuid,
  model text,
  redacted boolean,
  status text,
  PRIMARY KEY ((tenant_id,event_day), created_at, event_id)
) WITH CLUSTERING ORDER BY (created_at DESC, event_id ASC);
