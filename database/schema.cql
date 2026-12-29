-- Local development schema only. Production should use NetworkTopologyStrategy
-- with the actual datacenter names and a reviewed replication plan.
CREATE KEYSPACE IF NOT EXISTS vytron
WITH replication = {'class': 'SimpleStrategy', 'replication_factor': 1};

CREATE TABLE IF NOT EXISTS vytron.tenants_by_id (
    tenant_id uuid PRIMARY KEY,
    name text,
    status text,
    created_at timestamp
);

CREATE TABLE IF NOT EXISTS vytron.users_by_tenant (
    tenant_id uuid,
    user_id uuid,
    email text,
    display_name text,
    role text,
    status text,
    created_at timestamp,
    PRIMARY KEY ((tenant_id), user_id)
);
