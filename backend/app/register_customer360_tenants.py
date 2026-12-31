"""Register explicitly supplied legacy tenants for Customer 360 reconciliation.

Never scans tenants_by_id. Pass comma-separated tenant UUIDs through
VYTRON_TENANT_IDS after applying the additive reconciliation migration.
"""
import logging
import os
from datetime import datetime, timezone
from uuid import UUID

from app.cassandra_connection import create_cassandra_cluster


def register_tenants(session, tenant_ids):
    now = datetime.now(timezone.utc)
    registered = 0
    for tenant_id in tenant_ids:
        row = session.execute(
            "SELECT tenant_id,created_at FROM tenants_by_id WHERE tenant_id=%s",
            (tenant_id,),
        ).one()
        if row is None:
            raise ValueError(f"Tenant does not exist: {tenant_id}")
        session.execute(
            "INSERT INTO tenant_registry_by_shard (shard,tenant_id,created_at) VALUES (%s,%s,%s)",
            (tenant_id.int % 16,tenant_id,row.created_at or now),
        )
        registered += 1
    return registered


def parse_tenant_ids(raw):
    values = [value.strip() for value in (raw or "").split(",") if value.strip()]
    if not values:
        raise ValueError("Set VYTRON_TENANT_IDS to explicit tenant UUIDs; wildcard scans are disabled")
    parsed = [UUID(value) for value in values]
    if len(parsed) != len(set(parsed)):
        raise ValueError("VYTRON_TENANT_IDS contains duplicates")
    return parsed


def main():
    logging.basicConfig(level=os.getenv("LOG_LEVEL","INFO"))
    tenant_ids = parse_tenant_ids(os.getenv("VYTRON_TENANT_IDS",""))
    cluster = create_cassandra_cluster()
    try:
        session = cluster.connect(os.getenv("CASSANDRA_KEYSPACE","vytron"))
        count = register_tenants(session,tenant_ids)
        logging.info("Registered %s explicit legacy tenant(s) for Customer 360 reconciliation",count)
    finally:
        cluster.shutdown()


if __name__ == "__main__":
    main()
