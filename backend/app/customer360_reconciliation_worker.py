"""Bounded tenant-scoped Customer 360 index reconciliation.

This worker repairs missing deal/task projections by reading canonical tenant
partitions with Cassandra paging state. Tenant enumeration is via an explicit
sharded registry; no cluster-wide ALLOW FILTERING or table scan is used.
Normal delete paths still append durable delete events to the index outbox.
"""
import logging
import os
import time
from datetime import datetime, timezone
from uuid import UUID

from cassandra.query import SimpleStatement

from app.cassandra_connection import create_cassandra_cluster

log = logging.getLogger("vytron.customer360_reconciler")
TENANT_SHARDS = 16
PAGE_SIZE = 100
TENANTS_PER_SHARD = 50
RESOURCES = ("deals", "tasks")


def _project_deal(session, tenant_id, row):
    if not row.contact_id:
        return False
    session.execute(
        "INSERT INTO deals_by_contact "
        "(tenant_id,contact_id,updated_at,deal_id,title,pipeline,stage,value,currency,status) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (tenant_id,row.contact_id,row.updated_at,row.deal_id,row.title,
         row.pipeline,row.stage,row.value,row.currency,row.status),
    )
    return True


def _project_task(session, tenant_id, row):
    if not row.contact_id:
        return False
    session.execute(
        "INSERT INTO tasks_by_contact "
        "(tenant_id,contact_id,updated_at,task_id,title,assignee_id,due_at,priority,status) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (tenant_id,row.contact_id,row.updated_at,row.task_id,row.title,
         row.assignee_id,row.due_at,row.priority,row.status),
    )
    return True


def reconcile_tenant_resource_page(session, tenant_id, resource_type, now=None):
    """Apply one bounded canonical page and persist its opaque paging state."""
    if resource_type not in RESOURCES:
        raise ValueError("Unsupported Customer 360 reconciliation resource")
    now = now or datetime.now(timezone.utc)
    state = session.execute(
        "SELECT paging_state FROM customer360_reconciliation_state_by_tenant "
        "WHERE tenant_id=%s AND resource_type=%s",
        (tenant_id,resource_type),
    ).one()
    paging_state = getattr(state,"paging_state",None) if state else None
    if resource_type == "deals":
        query = (
            "SELECT deal_id,contact_id,updated_at,title,pipeline,stage,value,currency,status "
            "FROM deals_by_tenant WHERE tenant_id=%s"
        )
    else:
        query = (
            "SELECT task_id,contact_id,updated_at,title,assignee_id,due_at,priority,status "
            "FROM tasks_by_tenant WHERE tenant_id=%s"
        )
    statement = SimpleStatement(query, fetch_size=PAGE_SIZE)
    result = session.execute(statement,(tenant_id,),paging_state=paging_state)
    rows = list(result.current_rows or [])
    projected = 0
    for row in rows:
        if resource_type == "deals":
            projected += int(_project_deal(session,tenant_id,row))
        else:
            projected += int(_project_task(session,tenant_id,row))
    next_state = result.paging_state
    if next_state:
        session.execute(
            "INSERT INTO customer360_reconciliation_state_by_tenant "
            "(tenant_id,resource_type,paging_state,last_page_at,last_completed_at) "
            "VALUES (%s,%s,%s,%s,%s)",
            (tenant_id,resource_type,next_state,now,None),
        )
    else:
        session.execute(
            "DELETE FROM customer360_reconciliation_state_by_tenant "
            "WHERE tenant_id=%s AND resource_type=%s",
            (tenant_id,resource_type),
        )
        session.execute(
            "INSERT INTO customer360_reconciliation_state_by_tenant "
            "(tenant_id,resource_type,paging_state,last_page_at,last_completed_at) "
            "VALUES (%s,%s,%s,%s,%s)",
            (tenant_id,resource_type,None,now,now),
        )
    return {"tenant_id":str(tenant_id),"resource_type":resource_type,
            "rows_read":len(rows),"projections_repaired":projected,
            "has_more":bool(next_state)}


def reconcile_once(session, environment_id=None):
    now = datetime.now(timezone.utc)
    tenants_seen = 0
    pages = 0
    repaired = 0
    errors = 0
    for shard in range(TENANT_SHARDS):
        tenant_state = session.execute(
            "SELECT paging_state FROM customer360_reconciliation_shard_state_by_shard WHERE shard=%s",
            (shard,),
        ).one()
        tenant_paging_state = getattr(tenant_state,"paging_state",None) if tenant_state else None
        tenant_statement = SimpleStatement(
            "SELECT tenant_id FROM tenant_registry_by_shard WHERE shard=%s",
            fetch_size=TENANTS_PER_SHARD,
        )
        tenant_result = session.execute(
            tenant_statement,(shard,),paging_state=tenant_paging_state
        )
        tenants = list(tenant_result.current_rows or [])
        if tenant_result.paging_state:
            session.execute(
                "INSERT INTO customer360_reconciliation_shard_state_by_shard "
                "(shard,paging_state,updated_at) VALUES (%s,%s,%s)",
                (shard,tenant_result.paging_state,now),
            )
        else:
            session.execute(
                "DELETE FROM customer360_reconciliation_shard_state_by_shard WHERE shard=%s",
                (shard,),
            )
        for tenant in tenants:
            tenants_seen += 1
            for resource_type in RESOURCES:
                try:
                    result = reconcile_tenant_resource_page(session,tenant.tenant_id,resource_type,now)
                    pages += 1
                    repaired += result["projections_repaired"]
                except Exception:
                    errors += 1
                    log.exception("Customer 360 reconcile failed tenant=%s resource=%s",
                                  tenant.tenant_id,resource_type)
    session.execute(
        "INSERT INTO customer360_reconciliation_worker_heartbeat_by_environment "
        "(environment_id,last_seen_at,last_success_at,last_error_count,tenants_seen,pages_processed,projections_repaired) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s)",
        (environment_id or "default",now,now,errors,tenants_seen,pages,repaired),
    )
    return {"tenants_seen":tenants_seen,"pages":pages,"projections_repaired":repaired,"errors":errors}


def main():
    logging.basicConfig(level=os.getenv("LOG_LEVEL","INFO"))
    cluster = create_cassandra_cluster()
    session = cluster.connect(os.getenv("CASSANDRA_KEYSPACE","vytron"))
    interval = min(max(int(os.getenv("VYTRON_CUSTOMER360_RECONCILE_POLL_SECONDS","300")),30),3600)
    environment_id = os.getenv("VYTRON_ENVIRONMENT_ID","default")[:80]
    log.info("Customer 360 canonical reconciliation started (interval=%ss)",interval)
    try:
        while True:
            started = time.monotonic()
            try:
                result = reconcile_once(session,environment_id)
                log.info("Customer 360 reconciliation: %s",result)
            except Exception:
                log.exception("Customer 360 reconciliation cycle failed")
            time.sleep(max(1,interval-(time.monotonic()-started)))
    finally:
        cluster.shutdown()


if __name__ == "__main__":
    main()
