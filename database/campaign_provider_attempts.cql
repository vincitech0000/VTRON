-- Durable append-once journal for every external campaign provider submission.
-- Apply after database/campaign_dispatch.cql. The partition is one tenant dispatch;
-- attempt_number is monotonically allocated from the dispatch attempt_count.
CREATE TABLE IF NOT EXISTS vytron.campaign_dispatch_attempts_by_dispatch (
  tenant_id uuid, dispatch_id uuid, attempt_number int,
  provider text, idempotency_key text, state text,
  started_at timestamp, finished_at timestamp,
  provider_message_id text, error_code text,
  PRIMARY KEY ((tenant_id, dispatch_id), attempt_number)
) WITH CLUSTERING ORDER BY (attempt_number ASC);
