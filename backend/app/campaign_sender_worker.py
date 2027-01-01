"""Isolated Kafka consumer for guarded campaign Email sends.

This worker is dormant unless VYTRON_CAMPAIGN_SENDER_ENABLED=true. It consumes
campaign.dispatch.queued events from the existing campaign topic under a
separate consumer group, claims each queued dispatch, and sends only through a
tenant-configured provider that passes the sender's idempotency gate.
"""
import json
import logging
import os
import socket
import time
from datetime import datetime, timezone
from uuid import UUID

from app.cassandra_connection import create_cassandra_cluster, kafka_client_config

from kafka import KafkaConsumer
from kafka.structs import OffsetAndMetadata, TopicPartition

from app.telemetry import record_campaign_delivery_event
from app.campaign_dispatch import (
    DispatchBlocked,
    SUPPORTED_CHANNELS,
    idempotency_shard,
    recipient_idempotency_key,
    claim_due_dispatch_retries,
    complete_dispatch_retry,
    release_dispatch_retry_claim,
    schedule_dispatch_retry,
)
from app.campaign_email_resend import (
    ResendProviderError,
    create_tenant_resend_email_adapter,
)
from app.campaign_secrets import EnvironmentCampaignSecretResolver
from app.campaign_send_claims import (
    claim_queued_dispatch,
    release_dispatch_send_claim,
)
from app.campaign_sender import (
    DispatchReconciliationError,
    send_claimed_campaign_dispatch,
)

log = logging.getLogger("vytron.campaign_sender_worker")
TOPIC = "vytron.campaign.events"
GROUP = "vytron-campaign-senders"
SHARDS = 64
RETRY_SCAN_SECONDS = 1.0


def create_tenant_adapter(session, tenant_id: UUID):
    """Resolve only an explicitly enabled tenant Resend Email provider."""
    return create_tenant_resend_email_adapter(
        session, tenant_id, EnvironmentCampaignSecretResolver()
    )


def _terminal_dispatch_status(error: DispatchBlocked) -> str:
    message = str(error).casefold()
    if "no longer eligible" in message or "consent" in message:
        return "suppressed"
    return "failed"


def mark_dispatch_terminal(
    session,
    tenant_id: UUID,
    campaign_id: UUID,
    dispatch_id: UUID,
    attempt_count: int,
    status: str,
    error_code: str,
    now: datetime | None = None,
    channel: str | None = None,
) -> bool:
    """Conditionally finish a still-queued dispatch without overwriting races."""
    if status not in {"failed", "suppressed"}:
        raise ValueError("Terminal dispatch status must be failed or suppressed")
    updated_at = now or datetime.now(timezone.utc)
    failed_at = updated_at if status == "failed" else None
    suppressed_at = updated_at if status == "suppressed" else None
    by_id = session.execute(
        "UPDATE campaign_dispatch_by_id SET status=%s,attempt_count=%s,last_error=%s,"
        "updated_at=%s,failed_at=%s,suppressed_at=%s "
        "WHERE tenant_id=%s AND dispatch_id=%s IF status=%s",
        (
            status, attempt_count, error_code[:1000], updated_at, failed_at,
            suppressed_at, tenant_id, dispatch_id, "queued",
        ),
    ).one()
    by_campaign = session.execute(
        "UPDATE campaign_dispatch_by_campaign SET status=%s,attempt_count=%s,last_error=%s,"
        "updated_at=%s,failed_at=%s,suppressed_at=%s "
        "WHERE tenant_id=%s AND campaign_id=%s AND dispatch_id=%s IF status=%s",
        (
            status, attempt_count, error_code[:1000], updated_at, failed_at,
            suppressed_at, tenant_id, campaign_id, dispatch_id, "queued",
        ),
    ).one()
    # The two tenant projections live in different Cassandra partitions and
    # cannot be updated atomically. A process/partition failure can therefore
    # leave one terminal and the other queued. Read both authoritative states
    # after the LWTs so a later retry can finish the missing projection without
    # overwriting a dispatch that has independently progressed to sent/delivered.
    current_by_id = session.execute(
        "SELECT status FROM campaign_dispatch_by_id "
        "WHERE tenant_id=%s AND dispatch_id=%s",
        (tenant_id, dispatch_id),
    ).one()
    current_by_campaign = session.execute(
        "SELECT status FROM campaign_dispatch_by_campaign "
        "WHERE tenant_id=%s AND campaign_id=%s AND dispatch_id=%s",
        (tenant_id, campaign_id, dispatch_id),
    ).one()
    both_terminal = (
        current_by_id is not None
        and current_by_campaign is not None
        and str(getattr(current_by_id, "status", "") or "").casefold() == status
        and str(getattr(current_by_campaign, "status", "") or "").casefold() == status
    )
    if both_terminal and channel:
        # Delivery analytics uses an idempotent event key; this also repairs a
        # crash after both state projections committed but before analytics.
        record_campaign_delivery_event(
            session, tenant_id, campaign_id, dispatch_id, channel,
            status, updated_at, error_code,
        )
    return both_terminal


def _load_dispatch_for_worker(session, tenant_id: UUID, dispatch_id: UUID):
    return session.execute(
        "SELECT campaign_id,status,attempt_count,channel FROM campaign_dispatch_by_id "
        "WHERE tenant_id=%s AND dispatch_id=%s",
        (tenant_id, dispatch_id),
    ).one()


def process_queued_dispatch(
    session,
    tenant_id: UUID,
    dispatch_id: UUID,
    worker_id: str,
    adapter_factory=create_tenant_adapter,
    now: datetime | None = None,
) -> dict:
    """Process one queued dispatch once; duplicate Kafka events are harmless."""
    row = _load_dispatch_for_worker(session, tenant_id, dispatch_id)
    if not row:
        return {"status": "missing_dispatch"}
    if str(row.status or "").casefold() != "queued":
        return {"status": "already_progressed"}

    claim = claim_queued_dispatch(
        session, tenant_id, dispatch_id, worker_id, now=now
    )
    if claim is None:
        return {"status": "claim_unavailable"}

    attempt_count = int(row.attempt_count or 0) + 1
    try:
        adapter = adapter_factory(session, tenant_id)
        result = send_claimed_campaign_dispatch(
            session, tenant_id, dispatch_id, claim, adapter, now=now
        )
        return {
            "status": "sent",
            "dispatch_id": str(dispatch_id),
            "provider_message_id": result.provider_message_id,
        }
    except ResendProviderError as exc:
        try:
            due_at = schedule_dispatch_retry(
                session,
                tenant_id,
                row.campaign_id,
                dispatch_id,
                attempt_count,
                exc.error_code,
                now=now,
            )
            return {
                "status": "retry_scheduled",
                "dispatch_id": str(dispatch_id),
                "attempt_count": attempt_count,
                "due_at": due_at.isoformat(),
                "error_code": exc.error_code,
            }
        except DispatchBlocked as limit_error:
            mark_dispatch_terminal(
                session, tenant_id, row.campaign_id, dispatch_id,
                attempt_count, "failed", str(limit_error), now, getattr(row, "channel", None),
            )
            return {
                "status": "failed",
                "dispatch_id": str(dispatch_id),
                "reason": str(limit_error),
            }
    except DispatchReconciliationError:
        # The provider may already have accepted this idempotency key. Do not
        # advance the Kafka offset or mark the row failed; replay/reconcile it.
        raise
    except DispatchBlocked as exc:
        terminal = _terminal_dispatch_status(exc)
        mark_dispatch_terminal(
            session, tenant_id, row.campaign_id, dispatch_id,
            int(row.attempt_count or 0), terminal, str(exc), now, getattr(row, "channel", None),
        )
        return {
            "status": terminal,
            "dispatch_id": str(dispatch_id),
            "reason": str(exc),
        }
    finally:
        # A failed release is safe: the unique lease expires and can be taken over.
        release_dispatch_send_claim(session, claim)


def materialize_dispatch_projections(session, event: dict) -> bool:
    """Repair ledger projections from the durable reservation event.

    reserve_dispatch() appends the idempotency/outbox LWT before writing the
    tenant query projections. If the process exits between those operations,
    this consumer can safely recreate the projections with IF NOT EXISTS.
    """
    if not isinstance(event, dict) or event.get("event_type") != "campaign.dispatch.queued":
        return False
    try:
        tenant_id = UUID(str(event["tenant_id"]))
        campaign_id = UUID(str(event["campaign_id"]))
        dispatch_id = UUID(str(event["dispatch_id"]))
        contact_id = UUID(str(event["contact_id"]))
        channel = str(event["channel"]).casefold()
        created_at_raw = str(event["created_at"])
        created_at = datetime.fromisoformat(created_at_raw.replace("Z", "+00:00"))
        idempotency_key = str(event["idempotency_key"])
    except (KeyError, TypeError, ValueError):
        return False
    if channel not in SUPPORTED_CHANNELS:
        return False
    expected_key = recipient_idempotency_key(
        tenant_id, campaign_id, contact_id, channel
    )
    if idempotency_key != expected_key:
        return False

    reservation = session.execute(
        "SELECT dispatch_id FROM campaign_dispatch_idempotency_by_shard "
        "WHERE shard=%s AND tenant_id=%s AND campaign_id=%s AND idempotency_key=%s",
        (
            idempotency_shard(idempotency_key), tenant_id, campaign_id,
            idempotency_key,
        ),
    ).one()
    if not reservation or reservation.dispatch_id != dispatch_id:
        return False

    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    else:
        created_at = created_at.astimezone(timezone.utc)

    campaign = session.execute(
        "SELECT channel FROM campaigns_by_tenant "
        "WHERE tenant_id=%s AND campaign_id=%s",
        (tenant_id, campaign_id),
    ).one()
    if not campaign or str(campaign.channel).casefold() != channel:
        return False

    values = (
        tenant_id, campaign_id, dispatch_id, contact_id, channel, idempotency_key,
        "queued", 0, None, None, None, created_at, created_at,
        None, None, None, None,
    )
    session.execute(
        "INSERT INTO campaign_dispatch_by_campaign "
        "(tenant_id,campaign_id,dispatch_id,contact_id,channel,idempotency_key,status,attempt_count,"
        "provider,provider_message_id,last_error,queued_at,updated_at,sent_at,delivered_at,failed_at,suppressed_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
        values,
    )
    session.execute(
        "INSERT INTO campaign_dispatch_by_id "
        "(tenant_id,dispatch_id,campaign_id,contact_id,channel,idempotency_key,status,attempt_count,"
        "provider,provider_message_id,last_error,queued_at,updated_at,sent_at,delivered_at,failed_at,suppressed_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
        (
            tenant_id, dispatch_id, campaign_id, contact_id, channel, idempotency_key,
            "queued", 0, None, None, None, created_at, created_at,
            None, None, None, None,
        ),
    )
    record_campaign_delivery_event(
        session, tenant_id, campaign_id, dispatch_id, channel,
        "queued", created_at,
    )
    return True


def process_dispatch_event(
    session,
    event: dict,
    worker_id: str,
    adapter_factory=create_tenant_adapter,
    now: datetime | None = None,
) -> dict:
    """Handle canonical queued-dispatch events from the shared topic."""
    if not isinstance(event, dict) or event.get("event_type") != "campaign.dispatch.queued":
        return {"ignored": True}
    try:
        tenant_id = UUID(str(event["tenant_id"]))
        dispatch_id = UUID(str(event["dispatch_id"]))
    except (KeyError, TypeError, ValueError):
        return {"ignored": True, "reason": "invalid_dispatch_event"}
    if not materialize_dispatch_projections(session, event):
        return {"ignored": True, "reason": "invalid_or_unmaterializable_dispatch"}
    return process_queued_dispatch(
        session, tenant_id, dispatch_id, worker_id, adapter_factory, now
    )


def process_due_retry(
    session,
    shard: int,
    worker_id: str,
    adapter_factory=create_tenant_adapter,
    now: datetime | None = None,
) -> dict | None:
    """Claim and process at most one due retry from this shard."""
    claims = claim_due_dispatch_retries(
        session, shard, worker_id, now=now, limit=1
    )
    if not claims:
        return None
    retry = claims[0]
    try:
        result = process_queued_dispatch(
            session,
            retry["tenant_id"],
            retry["dispatch_id"],
            worker_id,
            adapter_factory,
            now,
        )
        if result["status"] == "claim_unavailable":
            release_dispatch_retry_claim(
                session, shard, retry["due_at"], retry["tenant_id"],
                retry["dispatch_id"], worker_id,
            )
            return result
        completed = complete_dispatch_retry(
            session,
            shard,
            retry["due_at"],
            retry["tenant_id"],
            retry["dispatch_id"],
            worker_id,
            now=now,
        )
        result["retry_claim_completed"] = completed
        return result
    except Exception:
        # Keep the due row and let its bounded lease expire. A replacement
        # worker will retry it; provider idempotency handles uncertain outcomes.
        raise


def _connect_cassandra():
    cluster = create_cassandra_cluster()
    session = cluster.connect(os.getenv("CASSANDRA_KEYSPACE", "vytron"))
    return cluster, session


def main():
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
    enabled = os.getenv("VYTRON_CAMPAIGN_SENDER_ENABLED", "false").casefold() == "true"
    if not enabled:
        log.warning("Campaign sender is disabled; set VYTRON_CAMPAIGN_SENDER_ENABLED=true after operational approval")
        return

    cluster, session = _connect_cassandra()
    brokers = [
        item.strip()
        for item in os.getenv("KAFKA_BOOTSTRAP_SERVERS", "kafka:9092").split(",")
        if item.strip()
    ]
    consumer = KafkaConsumer(
        TOPIC,
        bootstrap_servers=brokers,
        **kafka_client_config(),
        group_id=GROUP,
        enable_auto_commit=False,
        auto_offset_reset="earliest",
        value_deserializer=lambda value: json.loads(value.decode("utf-8")),
        max_poll_interval_ms=600000,
    )
    worker_id = os.getenv("VYTRON_CAMPAIGN_SENDER_ID") or (
        f"{socket.gethostname()}:{os.getpid()}"
    )
    retry_shard = 0
    last_retry_scan = 0.0
    log.info("VYTRON campaign sender worker started as %s", worker_id)
    try:
        while True:
            monotonic_now = time.monotonic()
            if monotonic_now - last_retry_scan >= RETRY_SCAN_SECONDS:
                try:
                    result = process_due_retry(session, retry_shard, worker_id)
                    if result:
                        log.info("Campaign retry processed: %s", result)
                except Exception:
                    log.exception("Campaign retry shard %s failed; lease will expire", retry_shard)
                retry_shard = (retry_shard + 1) % SHARDS
                last_retry_scan = monotonic_now

            records = consumer.poll(timeout_ms=500, max_records=50)
            for partition, messages in records.items():
                deferred_partition = False
                for message in messages:
                    try:
                        result = process_dispatch_event(
                            session, message.value, worker_id
                        )
                        if result.get("status") == "claim_unavailable":
                            # Another worker may own a still-live lease. Keep
                            # this Kafka event uncommitted so an expired/crashed
                            # owner cannot strand the queued dispatch.
                            consumer.seek(
                                TopicPartition(message.topic, message.partition),
                                message.offset,
                            )
                            time.sleep(1)
                            deferred_partition = True
                            break
                        if result.get("status") not in (None, "already_progressed"):
                            log.info("Campaign dispatch event processed: %s", result)
                        consumer.commit({
                            TopicPartition(message.topic, message.partition):
                                OffsetAndMetadata(message.offset + 1, "")
                        })
                    except Exception:
                        log.exception("Campaign dispatch event failed; Kafka offset will be replayed")
                        consumer.seek(
                            TopicPartition(message.topic, message.partition),
                            message.offset,
                        )
                        time.sleep(2)
                        deferred_partition = True
                        break
                if deferred_partition:
                    break
    finally:
        consumer.close()
        cluster.shutdown()


if __name__ == "__main__":
    main()
