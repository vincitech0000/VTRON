"""Bounded daily analytics rollup worker.

The immutable event ledger remains authoritative. This worker materializes
tenant/day aggregates and removes dirty markers with compare-and-set semantics,
so a concurrent event write cannot be silently hidden by a stale rollup.
"""
import json
import logging
import os
import time
from datetime import datetime, timezone
from uuid import UUID

from app.cassandra_connection import create_cassandra_cluster

log = logging.getLogger("vytron.analytics_rollup_worker")

SHARDS = 16
PAGE_LIMIT = 100
MAX_PAGES_PER_SHARD = 10
METRICS = (
    "contacts_created",
    "deals_created",
    "tasks_created",
    "conversations_created",
    "inbound_messages",
    "outbound_messages",
    "campaigns_created",
    "campaigns_scheduled",
)


def process_dirty_rollup(session, shard, tenant_id, metric_day, dirty_token, now=None):
    """Count the authoritative event partitions and publish a daily aggregate."""
    now = now or datetime.now(timezone.utc)
    metrics = {}
    event_count = 0
    for metric in METRICS:
        row = session.execute(
            "SELECT COUNT(*) AS total FROM analytics_events_by_tenant_day "
            "WHERE tenant_id=%s AND metric_day=%s AND metric=%s",
            (tenant_id, metric_day, metric),
        ).one()
        count = int(getattr(row, "total", 0) or 0) if row else 0
        metrics[metric] = count
        event_count += count

    session.execute(
        "INSERT INTO analytics_daily_rollups_by_tenant_day "
        "(tenant_id,metric_day,rolled_at,event_count,metrics_json) VALUES (%s,%s,%s,%s,%s)",
        (tenant_id, metric_day, now, event_count, json.dumps(metrics, sort_keys=True)),
    )
    applied = session.execute(
        "DELETE FROM analytics_rollup_dirty_by_shard "
        "WHERE shard=%s AND tenant_id=%s AND metric_day=%s IF dirty_token=%s",
        (shard, tenant_id, metric_day, dirty_token),
    ).one()
    return {
        "tenant_id": str(tenant_id),
        "metric_day": metric_day.isoformat(),
        "event_count": event_count,
        "metrics": metrics,
        "cleared": bool(getattr(applied, "applied", False)),
    }


def process_shard_once(session, shard, now=None, page_limit=PAGE_LIMIT):
    """Drain a bounded number of dirty entries from one shard."""
    now = now or datetime.now(timezone.utc)
    processed = 0
    cleared = 0
    errors = 0
    for _ in range(MAX_PAGES_PER_SHARD):
        rows = list(session.execute(
            "SELECT tenant_id,metric_day,dirty_token FROM analytics_rollup_dirty_by_shard "
            "WHERE shard=%s LIMIT %s",
            (shard, page_limit),
        ))
        if not rows:
            break
        made_progress = False
        for row in rows:
            try:
                result = process_dirty_rollup(
                    session, shard, row.tenant_id, row.metric_day, row.dirty_token, now
                )
                processed += 1
                cleared += int(result["cleared"])
                made_progress = made_progress or result["cleared"]
            except Exception:
                errors += 1
                log.exception(
                    "Analytics rollup failed tenant=%s day=%s",
                    row.tenant_id, row.metric_day,
                )
        # Avoid an endless loop if an entry repeatedly fails or its token
        # changes while this worker is processing it.
        if not made_progress:
            break
    return {"shard": shard, "processed": processed, "cleared": cleared, "errors": errors}


def reconcile_once(session, environment_id=None, worker_id=None, now=None):
    now = now or datetime.now(timezone.utc)
    processed = 0
    cleared = 0
    errors = 0
    for shard in range(SHARDS):
        result = process_shard_once(session, shard, now)
        processed += result["processed"]
        cleared += result["cleared"]
        errors += result["errors"]

    heartbeat_at = datetime.now(timezone.utc)
    environment = (environment_id or "default")[:80]
    worker = (worker_id or os.getenv("VYTRON_ANALYTICS_ROLLUP_WORKER_ID") or "analytics-rollup")[:120]
    previous = session.execute(
        "SELECT last_success_at FROM analytics_rollup_worker_heartbeat_by_environment "
        "WHERE environment_id=%s",
        (environment,),
    ).one()
    last_success = heartbeat_at if errors == 0 else (
        getattr(previous, "last_success_at", None) if previous else None
    )
    session.execute(
        "INSERT INTO analytics_rollup_worker_heartbeat_by_environment "
        "(environment_id,worker_id,last_seen_at,last_success_at,last_error_count,last_rollups,last_error_code) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s)",
        (environment,worker,heartbeat_at,last_success,errors,processed,
         "rollup_failed" if errors else None),
    )
    return {"processed": processed, "cleared": cleared, "errors": errors}


def main():
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
    cluster = create_cassandra_cluster()
    session = cluster.connect(os.getenv("CASSANDRA_KEYSPACE", "vytron"))
    interval = min(max(int(os.getenv("VYTRON_ANALYTICS_ROLLUP_POLL_SECONDS", "60")), 15), 3600)
    environment_id = os.getenv("VYTRON_ENVIRONMENT_ID", "default")[:80]
    worker_id = os.getenv("VYTRON_ANALYTICS_ROLLUP_WORKER_ID") or os.getenv("HOSTNAME", "analytics-rollup")
    log.info("VYTRON analytics rollup worker started (interval=%ss)", interval)
    try:
        while True:
            started = time.monotonic()
            try:
                result = reconcile_once(session, environment_id, worker_id)
                log.info("Analytics rollup cycle: %s", result)
            except Exception:
                log.exception("Analytics rollup cycle failed")
            time.sleep(max(1, interval - (time.monotonic() - started)))
    finally:
        cluster.shutdown()


if __name__ == "__main__":
    main()
