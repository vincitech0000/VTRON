
-- Customer 360 query tables. These are tenant/contact partitioned; no ALLOW FILTERING.
CREATE TABLE IF NOT EXISTS vytron.deals_by_contact (tenant_id uuid, contact_id uuid, deal_id uuid, title text, pipeline text, stage text, value decimal, currency text, status text, updated_at timestamp, PRIMARY KEY ((tenant_id, contact_id), deal_id));
CREATE TABLE IF NOT EXISTS vytron.tasks_by_contact (tenant_id uuid, contact_id uuid, task_id uuid, title text, description text, assignee_id uuid, due_at timestamp, priority text, status text, updated_at timestamp, PRIMARY KEY ((tenant_id, contact_id), task_id));
CREATE TABLE IF NOT EXISTS vytron.conversations_by_contact (tenant_id uuid, contact_id uuid, conversation_id uuid, channel text, status text, priority text, subject text, last_message_preview text, updated_at timestamp, created_at timestamp, PRIMARY KEY ((tenant_id, contact_id), conversation_id));
CREATE TABLE IF NOT EXISTS vytron.customer_activity_by_contact (tenant_id uuid, contact_id uuid, occurred_at timestamp, event_id uuid, event_type text, title text, description text, related_id uuid, channel text, actor_id uuid, PRIMARY KEY ((tenant_id, contact_id), occurred_at, event_id)) WITH CLUSTERING ORDER BY (occurred_at DESC, event_id DESC);
CREATE TABLE IF NOT EXISTS vytron.task_contact_by_id (tenant_id uuid, task_id uuid, contact_id uuid, PRIMARY KEY ((tenant_id), task_id));
