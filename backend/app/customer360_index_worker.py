"""Idempotent Customer 360 secondary-index outbox consumer.

Canonical contact/deal/task records remain in Cassandra. This worker replays
small, tenant-sharded projection events and can safely retry an event after a
crash because each projection write is keyed by its canonical update timestamp.
Run exactly one replica per environment; projection writes themselves are
idempotent and the outbox row is removed only after a successful apply.
"""
import json
import logging
import os
import time
from datetime import datetime, timezone
from uuid import UUID

from cassandra.auth import PlainTextAuthProvider
from cassandra.cluster import Cluster

log = logging.getLogger("vytron.customer360_index")
SHARDS = 16


def apply_index_event(session, event):
    tenant_id = event.tenant_id
    contact_id = event.contact_id
    resource_type = str(event.resource_type)
    action = str(event.action)
    updated_at = event.updated_at
    if resource_type not in {"deals", "tasks"} or action not in {"upsert", "delete"}:
        raise ValueError("Unsupported Customer 360 index event")
    if action == "delete":
        table = "deals_by_contact" if resource_type == "deals" else "tasks_by_contact"
        id_column = "deal_id" if resource_type == "deals" else "task_id"
        session.execute(
            f"DELETE FROM {table} WHERE tenant_id=%s AND contact_id=%s AND updated_at=%s AND {id_column}=%s",
            (tenant_id, contact_id, updated_at, event.resource_id),
        )
        return
    data = json.loads(event.payload_json or "{}")
    if not isinstance(data, dict):
        raise ValueError("Customer 360 index payload must be an object")
    if resource_type == "deals":
        session.execute(
            "INSERT INTO deals_by_contact (tenant_id,contact_id,updated_at,deal_id,title,pipeline,stage,value,currency,status) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (tenant_id, contact_id, updated_at, event.resource_id, data.get("title"),
             data.get("pipeline"), data.get("stage"), data.get("value"),
             data.get("currency"), data.get("status")),
        )
    else:
        session.execute(
            "INSERT INTO tasks_by_contact (tenant_id,contact_id,updated_at,task_id,title,assignee_id,due_at,priority,status) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (tenant_id, contact_id, updated_at, event.resource_id, data.get("title"),
             UUID(data["assignee_id"]) if data.get("assignee_id") else None,
             datetime.fromisoformat(data["due_at"].replace("Z", "+00:00")) if data.get("due_at") else None,
             data.get("priority"), data.get("status")),
        )


def process_customer360_outbox_once(session, shard, limit=100):
    rows = list(session.execute(
        "SELECT shard,created_at,event_id,tenant_id,contact_id,resource_type,resource_id,action,updated_at,payload_json "
        "FROM customer360_index_outbox_by_shard WHERE shard=%s LIMIT %s",
        (shard, limit),
    ))
    processed = 0
    for event in rows:
        apply_index_event(session, event)
        session.execute(
            "DELETE FROM customer360_index_outbox_by_shard WHERE shard=%s AND created_at=%s AND event_id=%s",
            (event.shard, event.created_at, event.event_id),
        )
        processed += 1
    return processed


def run_once(session):
    processed = 0
    for shard in range(SHARDS):
        processed += process_customer360_outbox_once(session, shard)
    session.execute(
        "INSERT INTO customer360_index_worker_heartbeat_by_environment "
        "(environment_id,last_seen_at,last_success_at,last_error_code,processed_count) VALUES (%s,%s,%s,%s,%s)",
        (os.getenv("VYTRON_ENVIRONMENT_ID", "default"),
         datetime.now(timezone.utc), datetime.now(timezone.utc), None, processed),
    )
    return processed


def main():
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
    hosts = [x.strip() for x in os.getenv("CASSANDRA_HOSTS", "cassandra").split(",") if x.strip()]
    username, password = os.getenv("CASSANDRA_USERNAME"), os.getenv("CASSANDRA_PASSWORD")
    auth = PlainTextAuthProvider(username=username, password=password) if username and password else None
    cluster = Cluster(hosts, port=int(os.getenv("CASSANDRA_PORT", "9042")), auth_provider=auth)
    session = cluster.connect(os.getenv("CASSANDRA_KEYSPACE", "vytron"))
    interval = min(max(int(os.getenv("VYTRON_CUSTOMER360_INDEX_POLL_SECONDS", "5")), 1), 60)
    try:
        while True:
            started = time.monotonic()
            try:
                processed = run_once(session)
                log.info("Customer 360 index outbox processed=%s", processed)
            except Exception:
                log.exception("Customer 360 index outbox cycle failed")
            time.sleep(max(0.0, interval - (time.monotonic() - started)))
    finally:
        cluster.shutdown()


if __name__ == "__main__":
    main()
