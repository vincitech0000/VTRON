-- Customer 360 one-time migration for existing VYTRON keyspaces.
-- Run against the vytron keyspace with cqlsh before deploying the Customer 360 API.
-- Existing tasks have no contact association; the new column is nullable until linked.
ALTER TABLE vytron.tasks_by_tenant ADD contact_id uuid;

CREATE TABLE IF NOT EXISTS vytron.deals_by_contact (
  tenant_id uuid, contact_id uuid, updated_at timestamp, deal_id uuid,
  title text, pipeline text, stage text, value decimal, currency text, status text,
  PRIMARY KEY ((tenant_id, contact_id), updated_at, deal_id)
) WITH CLUSTERING ORDER BY (updated_at DESC);

CREATE TABLE IF NOT EXISTS vytron.tasks_by_contact (
  tenant_id uuid, contact_id uuid, updated_at timestamp, task_id uuid,
  title text, assignee_id uuid, due_at timestamp, priority text, status text,
  PRIMARY KEY ((tenant_id, contact_id), updated_at, task_id)
) WITH CLUSTERING ORDER BY (updated_at DESC);

CREATE TABLE IF NOT EXISTS vytron.conversations_by_contact (
  tenant_id uuid, contact_id uuid, updated_at timestamp, conversation_id uuid,
  channel text, status text, priority text, subject text, last_message_preview text,
  PRIMARY KEY ((tenant_id, contact_id), updated_at, conversation_id)
) WITH CLUSTERING ORDER BY (updated_at DESC);

CREATE TABLE IF NOT EXISTS vytron.customer_activity_by_contact (
  tenant_id uuid, contact_id uuid, event_id timeuuid, occurred_at timestamp,
  event_type text, title text, description text, resource_type text,
  resource_id uuid, actor_id uuid,
  PRIMARY KEY ((tenant_id, contact_id), event_id)
) WITH CLUSTERING ORDER BY (event_id DESC);
