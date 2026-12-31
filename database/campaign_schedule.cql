CREATE TABLE IF NOT EXISTS vytron.campaign_schedule_due_by_shard (
  shard int, scheduled_at timestamp, campaign_id uuid, tenant_id uuid,
  PRIMARY KEY ((shard), scheduled_at, campaign_id)
) WITH CLUSTERING ORDER BY (scheduled_at ASC, campaign_id ASC);

CREATE TABLE IF NOT EXISTS vytron.campaign_scheduler_worker_heartbeat_by_environment (
  environment_id text PRIMARY KEY, worker_id text, last_seen_at timestamp,
  last_success_at timestamp, last_error_code text,
  launched_count int, deferred_count int, removed_count int
);
