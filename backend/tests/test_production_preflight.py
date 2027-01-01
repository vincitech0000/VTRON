import pytest

from app.production_preflight import validate_cassandra_replication


def test_production_replication_requires_network_topology_strategy_rf_three():
    result=validate_cassandra_replication(
        {"class":"NetworkTopologyStrategy","dc1":"3","dc2":"3"},
        ["dc1","dc2"],
    )
    assert result=={"dc1":3,"dc2":3}


@pytest.mark.parametrize("replication",[
    {"class":"SimpleStrategy","replication_factor":"3"},
    {"class":"NetworkTopologyStrategy","dc1":"2"},
    {"class":"NetworkTopologyStrategy"},
])
def test_production_replication_rejects_unsafe_strategies(replication):
    with pytest.raises(RuntimeError):
        validate_cassandra_replication(replication)


def test_production_replication_checks_explicit_datacenter_names():
    with pytest.raises(RuntimeError,match="datacenter is missing"):
        validate_cassandra_replication(
            {"class":"NetworkTopologyStrategy","dc1":"3"},["dc1","dc2"]
        )


from app.production_preflight import validate_mail_dns_records


def test_mail_dns_requires_matching_mx_spf_dkim_and_dmarc():
    result = validate_mail_dns_records(
        ["mail.example.com."],
        ["v=spf1 mx -all"],
        ["v=DMARC1; p=reject"],
        ["v=DKIM1; k=rsa; p=public-key"],
        "mail.example.com",
    )
    assert result == {"mx": "mail.example.com", "spf": True, "dmarc": True, "dkim": True}


@pytest.mark.parametrize("records", [
    ([], ["v=spf1 mx -all"], ["v=DMARC1; p=reject"], ["v=DKIM1; p=x"]),
    (["mail.example.com"], [], ["v=DMARC1; p=reject"], ["v=DKIM1; p=x"]),
    (["mail.example.com"], ["v=spf1 mx -all"], [], ["v=DKIM1; p=x"]),
    (["mail.example.com"], ["v=spf1 mx -all"], ["v=DMARC1; p=reject"], []),
])
def test_mail_dns_rejects_missing_required_record(records):
    with pytest.raises(RuntimeError):
        validate_mail_dns_records(*records, "mail.example.com")
