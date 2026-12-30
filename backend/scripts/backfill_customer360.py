#!/usr/bin/env python3
"""Idempotently backfill Customer 360 query tables for one Cassandra tenant.

Run after database/customer360.cql. The tenant UUID is required deliberately:
the script reads only tenant-partitioned canonical tables and never performs a
cluster-wide ALLOW FILTERING scan.
"""
import argparse
import os
from uuid import UUID

from cassandra.auth import PlainTextAuthProvider
from cassandra.cluster import Cluster


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant-id", required=True, type=UUID)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    hosts = [item.strip() for item in os.getenv("CASSANDRA_HOSTS", "127.0.0.1").split(",") if item.strip()]
    auth = None
    username, password = os.getenv("CASSANDRA_USERNAME"), os.getenv("CASSANDRA_PASSWORD")
    if username and password:
        auth = PlainTextAuthProvider(username=username, password=password)
    cluster = Cluster(hosts, port=int(os.getenv("CASSANDRA_PORT", "9042")), auth_provider=auth)
    session = cluster.connect(os.getenv("CASSANDRA_KEYSPACE", "vytron"))
    tenant_id = args.tenant_id
    counts = {"deals": 0, "tasks": 0, "conversations": 0}

    try:
        for row in session.execute(
            "SELECT deal_id,contact_id,updated_at,title,pipeline,stage,value,currency,status "
            "FROM deals_by_tenant WHERE tenant_id=%s", (tenant_id,)
        ):
            if row.contact_id is None or row.updated_at is None:
                continue
            counts["deals"] += 1
            if not args.dry_run:
                session.execute(
                    "INSERT INTO deals_by_contact (tenant_id,contact_id,updated_at,deal_id,title,pipeline,stage,value,currency,status) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (tenant_id,row.contact_id,row.updated_at,row.deal_id,row.title,row.pipeline,row.stage,row.value,row.currency,row.status),
                )

        for row in session.execute(
            "SELECT task_id,contact_id,updated_at,title,assignee_id,due_at,priority,status "
            "FROM tasks_by_tenant WHERE tenant_id=%s", (tenant_id,)
        ):
            if row.contact_id is None or row.updated_at is None:
                continue
            counts["tasks"] += 1
            if not args.dry_run:
                session.execute(
                    "INSERT INTO tasks_by_contact (tenant_id,contact_id,updated_at,task_id,title,assignee_id,due_at,priority,status) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (tenant_id,row.contact_id,row.updated_at,row.task_id,row.title,row.assignee_id,row.due_at,row.priority,row.status),
                )

        for row in session.execute(
            "SELECT conversation_id,contact_id,updated_at,channel,status,priority,subject,last_message_preview "
            "FROM conversations_by_id WHERE tenant_id=%s", (tenant_id,)
        ):
            if row.contact_id is None or row.updated_at is None:
                continue
            counts["conversations"] += 1
            if not args.dry_run:
                session.execute(
                    "INSERT INTO conversations_by_contact (tenant_id,contact_id,updated_at,conversation_id,channel,status,priority,subject,last_message_preview) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (tenant_id,row.contact_id,row.updated_at,row.conversation_id,row.channel,row.status,row.priority,row.subject,row.last_message_preview),
                )
    finally:
        cluster.shutdown()

    print(("DRY RUN - " if args.dry_run else "") + "Customer 360 backfill counts:")
    for name, count in counts.items():
        print(f"  {name}: {count}")
    print("Activity history is not fabricated; only new events are added to the activity timeline.")


if __name__ == "__main__":
    main()
