import pytest

from app.cassandra_connection import kafka_client_config


def test_development_kafka_keeps_explicit_local_plaintext(monkeypatch):
    monkeypatch.setenv("VYTRON_ENVIRONMENT", "development")
    monkeypatch.setenv("KAFKA_SECURITY_PROTOCOL", "PLAINTEXT")
    assert kafka_client_config()["security_protocol"] == "PLAINTEXT"


def test_production_kafka_rejects_plaintext(monkeypatch):
    monkeypatch.setenv("VYTRON_ENVIRONMENT", "production")
    monkeypatch.setenv("KAFKA_SECURITY_PROTOCOL", "PLAINTEXT")
    with pytest.raises(RuntimeError, match="plaintext is blocked"):
        kafka_client_config()


def test_production_sasl_ssl_requires_credentials(monkeypatch):
    monkeypatch.setenv("VYTRON_ENVIRONMENT", "production")
    monkeypatch.setenv("KAFKA_SECURITY_PROTOCOL", "SASL_SSL")
    monkeypatch.delenv("KAFKA_SASL_USERNAME", raising=False)
    monkeypatch.delenv("KAFKA_SASL_PASSWORD", raising=False)
    with pytest.raises(RuntimeError, match="SASL credentials"):
        kafka_client_config()


def test_sasl_ssl_returns_supported_client_config(monkeypatch):
    monkeypatch.setenv("VYTRON_ENVIRONMENT", "production")
    monkeypatch.setenv("KAFKA_SECURITY_PROTOCOL", "SASL_SSL")
    monkeypatch.setenv("KAFKA_SASL_MECHANISM", "SCRAM-SHA-512")
    monkeypatch.setenv("KAFKA_SASL_USERNAME", "vytron-worker")
    monkeypatch.setenv("KAFKA_SASL_PASSWORD", "test-secret")
    config = kafka_client_config()
    assert config["security_protocol"] == "SASL_SSL"
    assert config["sasl_mechanism"] == "SCRAM-SHA-512"


def test_background_worker_modules_import_shared_connection_helpers():
    from app import analytics_report_worker, campaign_sender_worker, workflow_worker
    assert callable(analytics_report_worker.create_cassandra_cluster)
    assert callable(campaign_sender_worker.create_cassandra_cluster)
    assert callable(campaign_sender_worker.kafka_client_config)
    assert callable(workflow_worker.create_cassandra_cluster)
    assert callable(workflow_worker.kafka_client_config)
