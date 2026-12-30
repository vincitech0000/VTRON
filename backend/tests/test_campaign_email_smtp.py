import json
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.campaign_dispatch import DispatchBlocked, ProviderSendRequest
from app.campaign_email_smtp import SmtpEmailAdapter, create_tenant_smtp_email_adapter


class FakeSMTP:
    def __init__(self, host, port, timeout):
        self.args = (host, port, timeout)
        self.started_tls = False
        self.logged_in = None
        self.message = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def starttls(self):
        self.started_tls = True

    def login(self, username, password):
        self.logged_in = (username, password)

    def send_message(self, message):
        self.message = message
        return {}


class ConfigSession:
    def __init__(self, row):
        self.row = row
        self.calls = []

    def execute(self, query, params):
        self.calls.append((query, params))
        return SimpleNamespace(one=lambda: self.row)


class Resolver:
    def __init__(self, value):
        self.value = value
        self.calls = []

    def resolve(self, tenant_id, credential_ref):
        self.calls.append((tenant_id, credential_ref))
        return self.value


def send_request(channel="email"):
    return ProviderSendRequest(
        tenant_id=uuid4(), campaign_id=uuid4(), dispatch_id=uuid4(),
        contact_id=uuid4(), channel=channel, template_id=uuid4(),
        recipient="customer@example.com",
        variables={"subject": "Hello", "body": "Campaign message"},
    )


def test_smtp_adapter_sends_with_tls_and_returns_message_id():
    smtp_instances = []

    def factory(host, port, timeout):
        instance = FakeSMTP(host, port, timeout)
        smtp_instances.append(instance)
        return instance

    adapter = SmtpEmailAdapter(
        {"host": "smtp.example.test", "port": 587, "username": "tenant-user",
         "password": "tenant-password", "from_email": "hello@example.test",
         "starttls": True},
        smtp_factory=factory,
    )
    result = adapter.send(send_request())
    assert result.provider_message_id.startswith("<")
    assert result.accepted_at.tzinfo == timezone.utc
    assert smtp_instances[0].started_tls is True
    assert smtp_instances[0].logged_in == ("tenant-user", "tenant-password")
    assert smtp_instances[0].message["To"] == "customer@example.com"


def test_smtp_adapter_rejects_non_email_channel():
    adapter = SmtpEmailAdapter(
        {"host": "smtp.example.test", "from_email": "hello@example.test"},
        smtp_factory=FakeSMTP,
    )
    with pytest.raises(DispatchBlocked):
        adapter.send(send_request("telegram"))


def test_smtp_adapter_requires_message_content():
    adapter = SmtpEmailAdapter(
        {"host": "smtp.example.test", "from_email": "hello@example.test"},
        smtp_factory=FakeSMTP,
    )
    request = send_request()
    request = ProviderSendRequest(
        **{**request.__dict__, "variables": {"subject": "Hello"}}
    )
    with pytest.raises(DispatchBlocked, match="body"):
        adapter.send(request)


def test_tenant_adapter_builder_checks_tenant_provider_and_resolves_secret():
    tenant = uuid4()
    row = SimpleNamespace(
        provider="smtp", credential_ref=f"env://{tenant}/SMTP_CONFIG",
        enabled=True, updated_at=datetime.now(timezone.utc),
    )
    session = ConfigSession(row)
    resolver = Resolver(json.dumps({
        "host": "smtp.example.test", "port": 465,
        "from_email": "hello@example.test", "use_ssl": True,
    }))
    adapter = create_tenant_smtp_email_adapter(session, tenant, resolver)
    assert adapter.provider_name == "smtp"
    assert resolver.calls == [(tenant, row.credential_ref)]
    assert session.calls[0][1] == (tenant, "email")


def test_tenant_adapter_builder_fails_closed_when_disabled():
    tenant = uuid4()
    row = SimpleNamespace(
        provider="smtp", credential_ref=f"env://{tenant}/SMTP_CONFIG",
        enabled=False, updated_at=datetime.now(timezone.utc),
    )
    with pytest.raises(DispatchBlocked, match="not enabled"):
        create_tenant_smtp_email_adapter(ConfigSession(row), tenant, Resolver("{}"))


def test_tenant_adapter_builder_rejects_provider_mismatch():
    tenant = uuid4()
    row = SimpleNamespace(
        provider="other", credential_ref=f"env://{tenant}/SMTP_CONFIG",
        enabled=True, updated_at=datetime.now(timezone.utc),
    )
    with pytest.raises(DispatchBlocked, match="not SMTP"):
        create_tenant_smtp_email_adapter(ConfigSession(row), tenant, Resolver("{}"))
