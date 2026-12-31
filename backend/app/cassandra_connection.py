"""Shared, fail-closed production connection policy for Cassandra and Kafka."""
import os
import ssl

from cassandra import ConsistencyLevel
from cassandra.auth import PlainTextAuthProvider
from cassandra.cluster import Cluster, ExecutionProfile, EXEC_PROFILE_DEFAULT


def create_cassandra_cluster():
    environment = os.getenv("VYTRON_ENVIRONMENT", "development").casefold()
    production = environment == "production"
    hosts = [item.strip() for item in os.getenv("CASSANDRA_HOSTS", "cassandra").split(",") if item.strip()]
    if not hosts:
        raise RuntimeError("CASSANDRA_HOSTS must contain at least one host")
    username = os.getenv("CASSANDRA_USERNAME", "")
    password = os.getenv("CASSANDRA_PASSWORD", "")
    if bool(username) != bool(password):
        raise RuntimeError("Cassandra username and password must be configured together")
    if production and not username:
        raise RuntimeError("Production Cassandra authentication is required")
    auth = PlainTextAuthProvider(username=username, password=password) if username else None

    ssl_enabled = os.getenv("CASSANDRA_SSL_ENABLED", "false").lower() in {"1", "true", "yes"}
    if production and not ssl_enabled:
        raise RuntimeError("Production worker connections require Cassandra TLS")
    ssl_context = None
    if ssl_enabled:
        ca_file = os.getenv("CASSANDRA_SSL_CA_FILE", "").strip() or None
        ssl_context = ssl.create_default_context(cafile=ca_file)
        cert_file = os.getenv("CASSANDRA_SSL_CERT_FILE", "").strip()
        key_file = os.getenv("CASSANDRA_SSL_KEY_FILE", "").strip()
        if bool(cert_file) != bool(key_file):
            raise RuntimeError("Cassandra client certificate and key must be configured together")
        if cert_file:
            ssl_context.load_cert_chain(certfile=cert_file, keyfile=key_file)

    consistency_name = os.getenv("CASSANDRA_CONSISTENCY_LEVEL", "LOCAL_QUORUM").upper()
    if production and consistency_name != "LOCAL_QUORUM":
        raise RuntimeError("Production Cassandra workers require LOCAL_QUORUM")
    consistency = getattr(ConsistencyLevel, consistency_name, None)
    if consistency is None:
        raise RuntimeError("Unsupported CASSANDRA_CONSISTENCY_LEVEL")
    profile = ExecutionProfile(consistency_level=consistency)
    return Cluster(
        contact_points=hosts,
        port=int(os.getenv("CASSANDRA_PORT", "9042")),
        auth_provider=auth,
        ssl_context=ssl_context,
        execution_profiles={EXEC_PROFILE_DEFAULT: profile},
    )


def kafka_client_config():
    environment = os.getenv("VYTRON_ENVIRONMENT", "development").casefold()
    production = environment == "production"
    protocol = os.getenv("KAFKA_SECURITY_PROTOCOL", "PLAINTEXT").upper()
    if production and protocol not in {"SSL", "SASL_SSL"}:
        raise RuntimeError("Production Kafka requires SSL or SASL_SSL; plaintext is blocked")
    config = {"security_protocol": protocol}
    ca_file = os.getenv("KAFKA_SSL_CA_FILE", "").strip()
    cert_file = os.getenv("KAFKA_SSL_CERT_FILE", "").strip()
    key_file = os.getenv("KAFKA_SSL_KEY_FILE", "").strip()
    if bool(cert_file) != bool(key_file):
        raise RuntimeError("Kafka client certificate and key must be configured together")
    if ca_file:
        config["ssl_cafile"] = ca_file
    if cert_file:
        config["ssl_certfile"] = cert_file
        config["ssl_keyfile"] = key_file
    if protocol.startswith("SASL_"):
        mechanism = os.getenv("KAFKA_SASL_MECHANISM", "PLAIN").upper()
        username = os.getenv("KAFKA_SASL_USERNAME", "")
        password = os.getenv("KAFKA_SASL_PASSWORD", "")
        if not username or not password:
            raise RuntimeError("Kafka SASL credentials are required")
        if mechanism not in {"PLAIN", "SCRAM-SHA-256", "SCRAM-SHA-512"}:
            raise RuntimeError("Unsupported Kafka SASL mechanism")
        config.update({
            "sasl_mechanism": mechanism,
            "sasl_plain_username": username,
            "sasl_plain_password": password,
        })
    return config
