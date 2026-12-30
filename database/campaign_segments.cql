-- Apply once to an existing VYTRON keyspace.
CREATE TABLE IF NOT EXISTS vytron.segments_by_tenant (
  tenant_id uuid, segment_id uuid, name text, definition_json text,
  created_at timestamp, updated_at timestamp,
  PRIMARY KEY ((tenant_id), segment_id)
);
