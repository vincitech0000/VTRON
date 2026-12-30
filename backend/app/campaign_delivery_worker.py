"""Relay the Cassandra campaign outbox and apply verified delivery callbacks."""
import json
import logging
import os
import time

from cassandra.auth import PlainTextAuthProvider
from cassandra.cluster import Cluster
from kafka import KafkaConsumer, KafkaProducer
from kafka.structs import OffsetAndMetadata, TopicPartition

from app.campaign_dispatch import apply_verified_delivery_event

log = logging.getLogger("vytron.campaign_delivery_worker")
SHARDS = 64
TOPIC = "vytron.campaign.events"
GROUP = "vytron-campaign-delivery-processors"


def relay_outbox_once(session, producer, limit=100):
    """Publish rows before deleting them; Kafka redelivery is expected and safe."""
    published = 0
    for shard in range(SHARDS):
        rows = list(session.execute(
            "SELECT shard,created_at,event_id,payload_json "
            "FROM campaign_dispatch_outbox_by_shard WHERE shard=%s LIMIT %s",
            (shard, limit),
        ))
        for row in rows:
            payload = json.loads(row.payload_json)
            if payload.get("provider_message_id"):
                stable_key = (
                    f"{payload.get('tenant_id', '')}:{payload.get('provider', '')}:"
                    f"{payload.get('provider_message_id')}"
                )
            else:
                stable_key = str(payload.get("dispatch_id") or row.event_id)
            producer.send(TOPIC, key=stable_key, value=payload).get(timeout=15)
            session.execute(
                "DELETE FROM campaign_dispatch_outbox_by_shard "
                "WHERE shard=%s AND created_at=%s AND event_id=%s",
                (row.shard, row.created_at, row.event_id),
            )
            published += 1
    return published


def process_event(session, event):
    """Process only verified webhook envelopes; other campaign events remain available to other groups."""
    if event.get("event_type") != "campaign.delivery.webhook.received":
        return {"ignored": True}
    return apply_verified_delivery_event(session, event)


def main():
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
    hosts = [x.strip() for x in os.getenv("CASSANDRA_HOSTS", "cassandra").split(",") if x.strip()]
    username, password = os.getenv("CASSANDRA_USERNAME"), os.getenv("CASSANDRA_PASSWORD")
    auth = PlainTextAuthProvider(username=username, password=password) if username and password else None
    cluster = Cluster(hosts, port=int(os.getenv("CASSANDRA_PORT", "9042")), auth_provider=auth)
    session = cluster.connect(os.getenv("CASSANDRA_KEYSPACE", "vytron"))
    brokers = [x.strip() for x in os.getenv("KAFKA_BOOTSTRAP_SERVERS", "kafka:9092").split(",") if x.strip()]
    producer = KafkaProducer(
        bootstrap_servers=brokers,
        key_serializer=lambda value: value.encode("utf-8"),
        value_serializer=lambda value: json.dumps(value).encode("utf-8"),
        acks="all",
        retries=5,
        enable_idempotence=True,
    )
    consumer = KafkaConsumer(
        TOPIC,
        bootstrap_servers=brokers,
        group_id=GROUP,
        enable_auto_commit=False,
        auto_offset_reset="earliest",
        value_deserializer=lambda value: json.loads(value.decode("utf-8")),
        max_poll_interval_ms=600000,
    )
    log.info("VYTRON campaign delivery worker started")
    last_relay = 0.0
    try:
        while True:
            now = time.monotonic()
            if now - last_relay >= 1:
                try:
                    count = relay_outbox_once(session, producer)
                    if count:
                        log.info("Relayed %s campaign outbox events", count)
                except Exception:
                    log.exception("Campaign outbox relay failed; rows remain available for retry")
                last_relay = now
            records = consumer.poll(timeout_ms=500, max_records=50)
            for _partition, messages in records.items():
                for message in messages:
                    try:
                        result = process_event(session, message.value)
                        if result.get("applied"):
                            log.info("Delivery state updated: %s", result)
                        consumer.commit({\n                            TopicPartition(message.topic, message.partition):\n                                OffsetAndMetadata(message.offset + 1, None)\n                        })
                    except Exception:
                        log.exception("Delivery event failed; retrying Kafka offset")
                        consumer.seek(TopicPartition(message.topic, message.partition), message.offset)
                        time.sleep(2)
                        break
    finally:
        consumer.close()
        producer.close()
        cluster.shutdown()


if __name__ == "__main__":
    main()
