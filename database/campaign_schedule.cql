CREATE TABLE IF NOT EXISTS vytron.campaign_schedule_due_by_shard (
  shard int, scheduled_at timestamp, campaign_id uuid, tenant_id uuid,
  PRIMARY KEY ((shard), scheduled_at, campaign_id)
) WITH CLUSTERING ORDER BY (scheduled_at ASC, campaign_id ASC);
