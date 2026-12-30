-- Apply once to existing VYTRON keyspaces before enabling the workflow worker.


-- Durable workflow execution state, delayed resumes and in-app notifications.
CREATE TABLE IF NOT EXISTS vytron.workflow_run_state_by_id (
  tenant_id uuid, run_id timeuuid, workflow_id uuid, steps_json text,
  payload_json text, actor_id uuid, step_index int, status text,
  attempts int, updated_at timestamp, error_text text,
  PRIMARY KEY ((tenant_id, run_id))
);
CREATE TABLE IF NOT EXISTS vytron.workflow_waits_by_shard (
  shard int, due_at timestamp, run_id timeuuid, tenant_id uuid,
  workflow_id uuid, PRIMARY KEY ((shard), due_at, run_id)
) WITH CLUSTERING ORDER BY (due_at ASC);
CREATE TABLE IF NOT EXISTS vytron.notifications_by_tenant (
  tenant_id uuid, user_id uuid, created_at timestamp, notification_id uuid,
  title text, body text, read_at timestamp,
  PRIMARY KEY ((tenant_id, user_id), created_at, notification_id)
) WITH CLUSTERING ORDER BY (created_at DESC);


-- Stable mapping from one domain event to each matching workflow run.
CREATE TABLE IF NOT EXISTS vytron.workflow_trigger_runs_by_event (
  tenant_id uuid, event_id uuid, workflow_id uuid, run_id timeuuid,
  status text, created_at timestamp,
  PRIMARY KEY ((tenant_id, event_id), workflow_id)
);


-- Cassandra outbox is the durable bridge between domain writes and Kafka.
CREATE TABLE IF NOT EXISTS vytron.workflow_outbox_by_shard (
  shard int, created_at timestamp, event_id uuid, payload_json text,
  PRIMARY KEY ((shard), created_at, event_id)
) WITH CLUSTERING ORDER BY (created_at ASC);

CREATE TABLE IF NOT EXISTS vytron.notifications_by_id (
  tenant_id uuid, user_id uuid, notification_id uuid, created_at timestamp,
  title text, body text, read_at timestamp,
  PRIMARY KEY ((tenant_id, user_id), notification_id)
);


-- Immutable workflow definition snapshots.
CREATE TABLE IF NOT EXISTS vytron.workflow_versions_by_tenant (
  tenant_id uuid, workflow_id uuid, version int, snapshot_json text, published_at timestamp,
  PRIMARY KEY ((tenant_id, workflow_id), version)
);
