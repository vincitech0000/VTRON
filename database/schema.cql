-- Development schema. Production: NetworkTopologyStrategy, RF=3 per DC,
-- authenticated Cassandra, TLS, LOCAL_QUORUM, backups and repair procedures.
CREATE KEYSPACE IF NOT EXISTS vytron
WITH replication = {'class': 'SimpleStrategy', 'replication_factor': 1};
CREATE TABLE IF NOT EXISTS vytron.tenants_by_id (tenant_id uuid PRIMARY KEY, name text, status text, created_at timestamp);
CREATE TABLE IF NOT EXISTS vytron.users_by_tenant (tenant_id uuid, user_id uuid, email text, display_name text, role text, password_hash text, status text, created_at timestamp, PRIMARY KEY ((tenant_id), user_id));
CREATE TABLE IF NOT EXISTS vytron.users_by_email (email text PRIMARY KEY, tenant_id uuid, user_id uuid, status text);
CREATE TABLE IF NOT EXISTS vytron.contacts_by_tenant (tenant_id uuid, contact_id uuid, full_name text, email text, phone text, status text, tags set<text>, custom_fields text, created_at timestamp, updated_at timestamp, PRIMARY KEY ((tenant_id), contact_id));
CREATE TABLE IF NOT EXISTS vytron.deals_by_tenant (tenant_id uuid, deal_id uuid, title text, contact_id uuid, pipeline text, stage text, value decimal, currency text, status text, created_at timestamp, updated_at timestamp, PRIMARY KEY ((tenant_id), deal_id));
CREATE TABLE IF NOT EXISTS vytron.tasks_by_tenant (tenant_id uuid, task_id uuid, title text, description text, assignee_id uuid, due_at timestamp, priority text, status text, created_at timestamp, updated_at timestamp, PRIMARY KEY ((tenant_id), task_id));
CREATE TABLE IF NOT EXISTS vytron.campaigns_by_tenant (tenant_id uuid, campaign_id uuid, name text, channel text, status text, audience_json text, content_json text, scheduled_at timestamp, created_at timestamp, updated_at timestamp, PRIMARY KEY ((tenant_id), campaign_id));
CREATE TABLE IF NOT EXISTS vytron.templates_by_tenant (tenant_id uuid, template_id uuid, name text, channel text, category text, body text, status text, created_at timestamp, updated_at timestamp, PRIMARY KEY ((tenant_id), template_id));
CREATE TABLE IF NOT EXISTS vytron.tags_by_tenant (tenant_id uuid, tag_id uuid, name text, color text, created_at timestamp, PRIMARY KEY ((tenant_id), tag_id));
CREATE TABLE IF NOT EXISTS vytron.otp_challenges_by_email (email text, challenge_id uuid, tenant_id uuid, user_id uuid, code_hash text, expires_at timestamp, attempts int, consumed boolean, PRIMARY KEY ((email), challenge_id));
CREATE TABLE IF NOT EXISTS vytron.audit_by_tenant (tenant_id uuid, event_day date, occurred_at timestamp, actor_id uuid, action text, resource_type text, resource_id uuid, details text, PRIMARY KEY ((tenant_id, event_day), occurred_at, resource_id)) WITH CLUSTERING ORDER BY (occurred_at DESC);
