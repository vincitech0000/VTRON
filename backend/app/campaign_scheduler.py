"""Distributed scheduler for due Campaign Studio campaigns.

Scheduled campaigns are converted into ordinary durable recipient dispatches
by the same tenant-scoped launch path used by the API. Per-recipient
idempotency reservations make duplicate scheduler attempts safe.
"""
import logging
import os
import socket
import time
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import UUID

from fastapi import HTTPException

from app.cassandra_connection import create_cassandra_cluster
from app.campaigns import launch_campaign

log = logging.getLogger("vytron.campaign_scheduler")
SHARDS = 16
BATCH_SIZE = 100


def _delete_due(session, row):
    session.execute(
        "DELETE FROM campaign_schedule_due_by_shard "
        "WHERE shard=%s AND scheduled_at=%s AND campaign_id=%s",
        (row.shard,row.scheduled_at,row.campaign_id),
    )


def process_due_campaigns_once(session, now=None):
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    launched = 0
    deferred = 0
    removed = 0
    for shard in range(SHARDS):
        rows = list(session.execute(
            "SELECT shard,scheduled_at,campaign_id,tenant_id "
            "FROM campaign_schedule_due_by_shard "
            "WHERE shard=%s AND scheduled_at<=%s LIMIT %s",
            (shard,now,BATCH_SIZE),
        ))
        for row in rows:
            campaign = session.execute(
                "SELECT status,scheduled_at,channel FROM campaigns_by_tenant "
                "WHERE tenant_id=%s AND campaign_id=%s",
                (row.tenant_id,row.campaign_id),
            ).one()
            if not campaign or str(campaign.status or "").casefold() != "scheduled":
                _delete_due(session,row)
                removed += 1
                continue
            if str(getattr(campaign,"channel","email") or "").casefold() != "email":
                log.warning("Removing scheduled campaign %s because its channel has no safe sender adapter",row.campaign_id)
                _delete_due(session,row)
                removed += 1
                continue
            scheduled_at = campaign.scheduled_at
            if scheduled_at is None:
                _delete_due(session,row)
                removed += 1
                continue
            if scheduled_at.tzinfo is None:
                scheduled_at = scheduled_at.replace(tzinfo=timezone.utc)
            if scheduled_at > now:
                continue
            request = SimpleNamespace(
                app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session))
            )
            system_user = {
                "tenant_id":str(row.tenant_id),
                "user_id":str(UUID(int=0)),
                "role":"owner",
                "email":"campaign-scheduler@system.invalid",
            }
            try:
                launch_campaign(str(row.campaign_id),request,system_user)
                _delete_due(session,row)
                launched += 1
            except HTTPException as exc:
                # Configuration/provider issues are retried on the next poll.
                # If a user paused/deleted the scheduled item, remove stale work.
                latest = session.execute(
                    "SELECT status FROM campaigns_by_tenant "
                    "WHERE tenant_id=%s AND campaign_id=%s",
                    (row.tenant_id,row.campaign_id),
                ).one()
                if not latest or str(latest.status or "").casefold() != "scheduled":
                    _delete_due(session,row)
                    removed += 1
                else:
                    deferred += 1
                    log.warning(
                        "Scheduled campaign %s remains pending (HTTP %s): %s",
                        row.campaign_id,exc.status_code,exc.detail,
                    )
            except Exception:
                deferred += 1
                log.exception("Scheduled campaign %s failed and will be retried",row.campaign_id)
    return {"launched":launched,"deferred":deferred,"removed":removed}


def main():
    logging.basicConfig(level=os.getenv("LOG_LEVEL","INFO"))
    cluster = create_cassandra_cluster()
    session = cluster.connect(os.getenv("CASSANDRA_KEYSPACE","vytron"))
    poll_seconds = min(max(int(os.getenv("VYTRON_CAMPAIGN_SCHEDULER_POLL_SECONDS","30")),5),300)
    environment_id = os.getenv("VYTRON_ENVIRONMENT_ID","default")[:80]
    worker_id = os.getenv("VYTRON_CAMPAIGN_SCHEDULER_WORKER_ID") or f"{socket.gethostname()}:{os.getpid()}"
    log.info("VYTRON campaign scheduler started as %s (poll=%ss)",worker_id,poll_seconds)
    try:
        while True:
            started = time.monotonic()
            now = datetime.now(timezone.utc)
            error_code = None
            counts = {"launched":0,"deferred":0,"removed":0}
            try:
                counts = process_due_campaigns_once(session,now)
                if any(counts.values()):
                    log.info("Campaign scheduler cycle: %s",counts)
            except Exception:
                error_code = "scheduler_cycle_error"
                log.exception("Campaign scheduler cycle failed; due rows remain available")
            heartbeat = datetime.now(timezone.utc)
            session.execute(
                "INSERT INTO campaign_scheduler_worker_heartbeat_by_environment "
                "(environment_id,worker_id,last_seen_at,last_success_at,last_error_code,launched_count,deferred_count,removed_count) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                (environment_id,worker_id,heartbeat,None if error_code else heartbeat,
                 error_code,counts["launched"],counts["deferred"],counts["removed"]),
            )
            time.sleep(max(1,poll_seconds-(time.monotonic()-started)))
    finally:
        cluster.shutdown()


if __name__ == "__main__":
    main()
