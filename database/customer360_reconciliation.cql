-- Tenant registry and bounded Customer 360 reconciliation state.
CREATE TABLE IF NOT EXISTS vytron.tenant_registry_by_shard (
  shard int, tenant_id uuid, created_at timestamp,
  PRIMARY KEY ((shard), tenant_id)
);

CREATE TABLE IF NOT EXISTS vytron.customer360_reconciliation_state_by_tenant (
  tenant_id uuid, resource_type text, paging_state blob,
  last_page_at timestamp, last_completed_at timestamp,
  PRIMARY KEY ((tenant_id), resource_type)
);

CREATE TABLE IF NOT EXISTS vytron.customer360_reconciliation_worker_heartbeat_by_environment (
  environment_id text PRIMARY KEY, last_seen_at timestamp, last_success_at timestamp,
  last_error_count int, tenants_seen int, pages_processed int, projections_repaired int
);

CREATE TABLE IF NOT EXISTS vytron.customer360_reconciliation_shard_state_by_shard (
  shard int PRIMARY KEY, paging_state blob, updated_at timestamp
);
