"""Live production dependency preflight.

Run inside the backend container with the same environment, trust roots and
service credentials that will be used by the application. It never sends mail
or publishes Kafka records.
"""
import logging
import os
import smtplib
import ssl
import sys

from app.cassandra_connection import create_cassandra_cluster, kafka_client_config


def validate_cassandra_replication(replication, expected_datacenters=None):
    replication = dict(replication or {})
    strategy = str(replication.get("class",""))
    if not strategy.casefold().endswith("networktopologystrategy"):
        raise RuntimeError("Keyspace must use NetworkTopologyStrategy")
    factors = {
        name: int(value)
        for name,value in replication.items()
        if name != "class"
    }
    if not factors:
        raise RuntimeError("Keyspace has no datacenter replication factors")
    expected = [x.strip() for x in (expected_datacenters or []) if x.strip()]
    names = expected or list(factors)
    missing = [name for name in names if name not in factors]
    if missing:
        raise RuntimeError("Expected Cassandra datacenter is missing from keyspace replication")
    undersized = [name for name in names if factors[name] < 3]
    if undersized:
        raise RuntimeError("Every production Cassandra datacenter must have RF >= 3")
    return factors


def check_cassandra():
    cluster = create_cassandra_cluster()
    try:
        session = cluster.connect(os.getenv("CASSANDRA_KEYSPACE","vytron"))
        session.execute("SELECT release_version FROM system.local",timeout=5).one()
        row = session.execute(
            "SELECT replication FROM system_schema.keyspaces WHERE keyspace_name=%s",
            (os.getenv("CASSANDRA_KEYSPACE","vytron"),),
            timeout=5,
        ).one()
        if not row:
            raise RuntimeError("Production keyspace is missing")
        expected = os.getenv("CASSANDRA_EXPECTED_DCS","").split(",")
        factors = validate_cassandra_replication(row.replication,expected)
        return {"datacenters":factors}
    finally:
        cluster.shutdown()


def check_kafka():
    from kafka import KafkaConsumer

    brokers = [
        x.strip() for x in os.getenv("KAFKA_BOOTSTRAP_SERVERS","").split(",") if x.strip()
    ]
    if not brokers:
        raise RuntimeError("KAFKA_BOOTSTRAP_SERVERS is not configured")
    consumer = KafkaConsumer(
        bootstrap_servers=brokers,
        **kafka_client_config(),
        enable_auto_commit=False,
        api_version_auto_timeout_ms=8000,
        request_timeout_ms=8000,
    )
    try:
        topics = consumer.topics()
        return {"metadata_available":True,"topic_count":len(topics)}
    finally:
        consumer.close()


def check_redis():
    from redis import Redis

    url = os.getenv("REDIS_URL","")
    if not url.startswith("rediss://"):
        raise RuntimeError("Production Redis must use rediss://")
    options = {"decode_responses":True,"socket_connect_timeout":5,"socket_timeout":5}
    ca_file = os.getenv("REDIS_SSL_CA_FILE","").strip()
    if ca_file:
        options.update({"ssl_ca_certs":ca_file,"ssl_cert_reqs":"required"})
    client = Redis.from_url(url,**options)
    try:
        if not client.ping():
            raise RuntimeError("Redis PING did not return true")
        return {"ping":"ok"}
    finally:
        client.close()


def check_minio():
    from app.object_storage import get_object_storage

    storage = get_object_storage()
    if storage is None:
        raise RuntimeError("MinIO credentials or endpoint are missing")
    if os.getenv("MINIO_SECURE","false").casefold() != "true":
        raise RuntimeError("Production MinIO must use TLS")
    if not storage.client.bucket_exists(storage.bucket):
        raise RuntimeError("Configured MinIO bucket does not exist")
    return {"bucket_exists":True,"bucket":storage.bucket}


def check_smtp():
    host = os.getenv("SMTP_HOST","").strip()
    username = os.getenv("SMTP_USERNAME","")
    password = os.getenv("SMTP_PASSWORD","")
    if not host or not username or not password:
        raise RuntimeError("SMTP host and authenticated credentials are required")
    port = int(os.getenv("SMTP_PORT","465"))
    timeout = min(max(int(os.getenv("SMTP_TIMEOUT","10")),3),30)
    use_ssl = os.getenv("SMTP_USE_SSL","false").casefold() == "true"
    starttls = os.getenv("SMTP_STARTTLS","false").casefold() == "true"
    if use_ssl == starttls:
        raise RuntimeError("Choose exactly one SMTP TLS mode")
    context = ssl.create_default_context()
    if use_ssl:
        with smtplib.SMTP_SSL(host,port,timeout=timeout,context=context) as client:
            client.ehlo()
            client.login(username,password)
    else:
        with smtplib.SMTP(host,port,timeout=timeout) as client:
            client.ehlo()
            client.starttls(context=context)
            client.ehlo()
            client.login(username,password)
    return {"authenticated_tls":True}


CHECKS = (
    ("Cassandra",check_cassandra),
    ("Kafka",check_kafka),
    ("Redis",check_redis),
    ("MinIO",check_minio),
    ("SMTP",check_smtp),
)


def main():
    logging.basicConfig(level=os.getenv("LOG_LEVEL","INFO"))
    if os.getenv("VYTRON_ENVIRONMENT","").casefold() != "production":
        print("Refusing to run production preflight unless VYTRON_ENVIRONMENT=production")
        return 2
    failures = 0
    for name,check in CHECKS:
        try:
            result = check()
            print(f"PASS {name}: {result}")
        except Exception as exc:
            # Exception text can contain service URLs or credentials; print type only.
            failures += 1
            print(f"FAIL {name}: {type(exc).__name__}")
    if failures:
        print(f"Production preflight failed ({failures}/{len(CHECKS)} checks). Do not open public traffic.")
        return 1
    print(f"Production preflight passed ({len(CHECKS)}/{len(CHECKS)} checks).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
