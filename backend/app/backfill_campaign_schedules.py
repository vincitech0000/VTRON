"""Backfill the scheduled-campaign due index for explicitly supplied tenants.

This utility never enumerates tenants globally. Supply tenant UUIDs through
VYTRON_TENANT_IDS after applying database/campaign_schedule.cql.
"""
import logging
import os
from datetime import datetime, timezone
from uuid import UUID

from cassandra.query import SimpleStatement

from app.cassandra_connection import create_cassandra_cluster

log = logging.getLogger("vytron.campaign_schedule_backfill")
PAGE_SIZE = 200
DEFAULT_MAX_CAMPAIGNS_PER_TENANT = 100000
MAX_ALLOWED_CAMPAIGNS_PER_TENANT = 500000


def parse_tenant_ids(raw):
    values=[item.strip() for item in (raw or "").split(",") if item.strip()]
    if not values:
        raise ValueError("Set VYTRON_TENANT_IDS to explicit tenant UUIDs; global tenant scans are disabled")
    tenants=[UUID(value) for value in values]
    if len(tenants)!=len(set(tenants)):
        raise ValueError("VYTRON_TENANT_IDS contains duplicate UUIDs")
    return tenants


def backfill_tenant_schedules(session,tenant_id,max_campaigns=DEFAULT_MAX_CAMPAIGNS_PER_TENANT):
    if not 1<=max_campaigns<=MAX_ALLOWED_CAMPAIGNS_PER_TENANT:
        raise ValueError("max_campaigns must be between 1 and 500000")
    statement=SimpleStatement(
        "SELECT campaign_id,status,scheduled_at FROM campaigns_by_tenant WHERE tenant_id=%s",
        fetch_size=PAGE_SIZE,
    )
    scheduled=0
    scanned=0
    now=datetime.now(timezone.utc)
    for row in session.execute(statement,(tenant_id,)):
        scanned+=1
        if scanned>max_campaigns:
            raise RuntimeError(
                f"Tenant {tenant_id} exceeded backfill safety limit {max_campaigns}; "
                "increase VYTRON_CAMPAIGN_SCHEDULE_BACKFILL_MAX_PER_TENANT explicitly and rerun"
            )
        if str(row.status or "").casefold()!="scheduled" or row.scheduled_at is None:
            continue
        scheduled_at=row.scheduled_at
        if scheduled_at.tzinfo is None:
            scheduled_at=scheduled_at.replace(tzinfo=timezone.utc)
        session.execute(
            "INSERT INTO campaign_schedule_due_by_shard "
            "(shard,scheduled_at,campaign_id,tenant_id) VALUES (%s,%s,%s,%s)",
            (row.campaign_id.int%16,scheduled_at,row.campaign_id,tenant_id),
        )
        scheduled+=1
    return {"tenant_id":str(tenant_id),"campaigns_scanned":scanned,"scheduled_rows_indexed":scheduled,"completed_at":now.isoformat()}


def main():
    logging.basicConfig(level=os.getenv("LOG_LEVEL","INFO"))
    tenants=parse_tenant_ids(os.getenv("VYTRON_TENANT_IDS",""))
    try:
        maximum=int(os.getenv("VYTRON_CAMPAIGN_SCHEDULE_BACKFILL_MAX_PER_TENANT",str(DEFAULT_MAX_CAMPAIGNS_PER_TENANT)))
    except ValueError as exc:
        raise ValueError("VYTRON_CAMPAIGN_SCHEDULE_BACKFILL_MAX_PER_TENANT must be an integer") from exc
    if not 1<=maximum<=MAX_ALLOWED_CAMPAIGNS_PER_TENANT:
        raise ValueError("Backfill maximum must be between 1 and 500000")
    cluster=create_cassandra_cluster()
    try:
        session=cluster.connect(os.getenv("CASSANDRA_KEYSPACE","vytron"))
        for tenant_id in tenants:
            result=backfill_tenant_schedules(session,tenant_id,maximum)
            log.info("Scheduled campaign index backfill: %s",result)
    finally:
        cluster.shutdown()


if __name__=="__main__":
    main()
