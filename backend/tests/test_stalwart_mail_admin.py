from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4
import json

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException

from app.stalwart_mail_admin import (
    MailDomainInput, MailboxInput, MailboxPasswordInput,
    StalwartJmapClient, StalwartJmapError, create_mailbox,
    register_mail_domain, reset_mailbox_password, verify_mail_domain,
    list_mail_domains, list_mailboxes,
)


class LwtRow:
    def __init__(self, applied, **values):
        self.applied = applied
        for key, value in values.items():
            setattr(self, key, value)
    def __getitem__(self, index):
        return [self.applied][index]
    def __len__(self):
        return 1


class Result:
    def __init__(self, row=None, rows=None):
        self.row = row
        self.rows = list(rows or [])
    def one(self): return self.row
    def __iter__(self): return iter(self.rows)


class FakeSession:
    def __init__(self):
        self.calls = []
        self.domain_claims = {}
        self.mailbox_claims = {}
        self.domain_rows = {}
        self.mailbox_rows = {}
        self.sync_credentials = {}
        self.sync_registry = []
    def execute(self, query, params):
        self.calls.append((query, params))
        if query.startswith("INSERT INTO mail_domain_claims_by_name"):
            domain, tenant, token, verification, status, sid, created, updated = params
            if domain in self.domain_claims:
                return Result(LwtRow(False))
            row = SimpleNamespace(tenant_id=tenant, verification_token=token,
                verification_status=verification, status=status, stalwart_domain_id=sid,
                created_at=created, updated_at=updated)
            self.domain_claims[domain] = row
            return Result(LwtRow(True))
        if query.startswith("SELECT tenant_id,verification_token"):
            return Result(self.domain_claims.get(params[0]))
        if query.startswith("INSERT INTO mail_domains_by_tenant"):
            tenant, domain, verification, status, token, sid, created, updated = params
            self.domain_rows[(tenant, domain)] = SimpleNamespace(domain_name=domain,
                verification_status=verification, status=status, verification_token=token, stalwart_domain_id=sid,
                created_at=created, updated_at=updated)
            return Result()
        if query.startswith("SELECT domain_name,verification_status"):
            tenant = params[0]
            return Result(rows=[v for (t, _), v in self.domain_rows.items() if t == tenant])
        if query.startswith("UPDATE mail_domain_claims_by_name"):
            verification, status, sid, updated, domain = params
            row = self.domain_claims[domain]
            row.verification_status, row.status, row.stalwart_domain_id, row.updated_at = verification, status, sid, updated
            return Result()
        if query.startswith("UPDATE mail_domains_by_tenant"):
            verification, status, sid, updated, tenant, domain = params
            row = self.domain_rows[(tenant, domain)]
            row.verification_status, row.status, row.stalwart_domain_id, row.updated_at = verification, status, sid, updated
            return Result()
        if query.startswith("SELECT tenant_id,mailbox_id,status"):
            return Result(self.mailbox_claims.get(params[0]))
        if query.startswith("INSERT INTO mailbox_claims_by_email"):
            email, tenant, mid, status, created, updated = params
            if email in self.mailbox_claims:
                return Result(LwtRow(False))
            self.mailbox_claims[email] = SimpleNamespace(tenant_id=tenant, mailbox_id=mid, status=status)
            return Result(LwtRow(True, mailbox_id=mid))
        if query.startswith("INSERT INTO mailboxes_by_tenant"):
            tenant, mid, email, domain, sid, display, quota, status, created, updated = params
            self.mailbox_rows[(tenant, mid)] = SimpleNamespace(mailbox_id=mid, email=email,
                domain_name=domain, stalwart_account_id=sid, display_name=display,
                quota_bytes=quota, status=status, created_at=created, updated_at=updated)
            return Result()
        if query.startswith("INSERT INTO mailbox_sync_credentials_by_mailbox"):
            tenant, mid, email, account, key_id, key_cipher, enabled, state, last_sync, created, updated = params
            self.sync_credentials[(tenant,mid)] = SimpleNamespace(
                api_key_id=key_id, api_key_cipher=key_cipher, enabled=enabled,
                email_state=state, last_sync_at=last_sync,
            )
            return Result()
        if query.startswith("INSERT INTO mailbox_sync_registry_by_shard"):
            self.sync_registry.append(params)
            return Result()
        if query.startswith("UPDATE mailboxes_by_tenant SET stalwart_account_id"):
            sid, status, updated, tenant, mid = params
            row = self.mailbox_rows[(tenant, mid)]
            row.stalwart_account_id, row.status, row.updated_at = sid, status, updated
            return Result()
        if query.startswith("UPDATE mailbox_claims_by_email"):
            status, updated, email = params
            self.mailbox_claims[email].status = status
            return Result()
        if query.startswith("SELECT email,stalwart_account_id,status"):
            return Result(self.mailbox_rows.get((params[0], params[1])))
        if query.startswith("SELECT enabled FROM mailbox_sync_credentials_by_mailbox"):
            row = self.sync_credentials.get((params[0],params[1]))
            return Result(SimpleNamespace(enabled=row.enabled) if row else None)
        if query.startswith("UPDATE mailboxes_by_tenant SET updated_at"):
            updated, tenant, mid = params
            self.mailbox_rows[(tenant, mid)].updated_at = updated
            return Result()
        if query.startswith("SELECT mailbox_id,email,domain_name"):
            tenant, limit = params
            return Result(rows=list(v for (t, _), v in self.mailbox_rows.items() if t == tenant)[:limit])
        raise AssertionError("Unexpected Cassandra query: " + query)


class FakeStalwart:
    def __init__(self):
        self.domains = []
        self.accounts = []
        self.password_resets = []
        self.sync_keys = []
    def ensure_domain(self, name, marker):
        self.domains.append((name, marker))
        return "domain-stalwart-id"
    def ensure_account(self, local, domain_id, display, password, quota, marker):
        self.accounts.append((local, domain_id, display, password, quota, marker))
        return "account-stalwart-id"
    def ensure_mail_sync_api_key(self, account_id, mailbox_id):
        self.sync_keys.append((account_id, mailbox_id))
        return "mail-sync-key-id", "API_secret_for_mail_sync"
    def reset_password(self, account_id, password):
        self.password_resets.append((account_id, password))


@pytest.fixture(autouse=True)
def configure_sync_credential_encryption(monkeypatch):
    monkeypatch.setenv("VYTRON_MAIL_SYNC_KEY", Fernet.generate_key().decode("ascii"))


def req(session, stalwart=None):
    state = SimpleNamespace(cassandra_session=session)
    if stalwart is not None:
        state.stalwart_jmap = stalwart
    return SimpleNamespace(app=SimpleNamespace(state=state))


def user(tenant=None):
    return {"tenant_id": str(tenant or uuid4()), "user_id": str(uuid4()), "role": "owner"}


def test_stalwart_jmap_client_sends_management_bearer_and_parses_created_id():
    captured = {}
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self, _limit):
            return json.dumps({"methodResponses":[["x:Domain/set",{"created":{"new1":{"id":"domain-1"}}},"vytron"]]}).encode()
    def opener(request, timeout):
        captured["request"] = request
        captured["timeout"] = timeout
        return Response()
    client = StalwartJmapClient("https://mail.example.test", "secret-token", opener=opener)
    response = client._call("x:Domain/set", {"create":{"new1":{"name":"example.test"}}})
    assert response["created"]["new1"]["id"] == "domain-1"
    assert captured["request"].get_header("Authorization") == "Bearer secret-token"
    payload = json.loads(captured["request"].data)
    assert payload["using"] == ["urn:ietf:params:jmap:core", "urn:stalwart:jmap"]


def test_stalwart_jmap_requires_https_and_token():
    with pytest.raises(StalwartJmapError, match="HTTPS"):
        StalwartJmapClient("http://mail.example.test", "token")
    with pytest.raises(StalwartJmapError, match="token"):
        StalwartJmapClient("https://mail.example.test", "")


def test_stalwart_jmap_errors_are_sanitized():
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self, _limit):
            return b'{"methodResponses":[["error",{"type":"forbidden","detail":"secret leaked"},"vytron"]]}'
    client = StalwartJmapClient("https://mail.example.test", "token", opener=lambda *_args, **_kw: Response())
    with pytest.raises(StalwartJmapError, match="rejected") as exc:
        client._call("x:Domain/set", {})
    assert "secret leaked" not in str(exc.value)


def test_domain_registration_uses_global_claim_and_returns_dns_challenge():
    tenant = uuid4()
    session = FakeSession()
    result = register_mail_domain(MailDomainInput(name="Example.COM."), req(session), user(tenant))
    assert result["domain"] == "example.com"
    assert result["verification"]["record_name"] == "_vytron-verification.example.com"
    assert result["verification"]["record_value"].startswith("vytron-verification=")
    assert session.domain_claims["example.com"].tenant_id == tenant


def test_domain_claim_cannot_be_taken_by_another_tenant():
    first, second = uuid4(), uuid4()
    session = FakeSession()
    register_mail_domain(MailDomainInput(name="example.com"), req(session), user(first))
    with pytest.raises(HTTPException) as exc:
        register_mail_domain(MailDomainInput(name="example.com"), req(session), user(second))
    assert exc.value.status_code == 409


def test_domain_verification_checks_dns_before_stalwart(monkeypatch):
    tenant = uuid4()
    session = FakeSession()
    register_mail_domain(MailDomainInput(name="example.com"), req(session), user(tenant))
    fake = FakeStalwart()
    monkeypatch.setattr("app.stalwart_mail_admin._dns_txt_values", lambda _name: [])
    with pytest.raises(HTTPException) as exc:
        verify_mail_domain("example.com", req(session, fake), user(tenant))
    assert exc.value.status_code == 409
    assert fake.domains == []


def test_domain_verification_provisions_stalwart_after_dns_proof(monkeypatch):
    tenant = uuid4()
    session = FakeSession()
    registration = register_mail_domain(MailDomainInput(name="example.com"), req(session), user(tenant))
    fake = FakeStalwart()
    monkeypatch.setattr("app.stalwart_mail_admin._dns_txt_values",
        lambda name: [registration["verification"]["record_value"]])
    result = verify_mail_domain("example.com", req(session, fake), user(tenant))
    assert result["status"] == "active"
    assert fake.domains[0][0] == "example.com"
    assert session.domain_claims["example.com"].stalwart_domain_id == "domain-stalwart-id"


def test_domain_list_is_tenant_partition_scoped():
    first, second = uuid4(), uuid4()
    session = FakeSession()
    register_mail_domain(MailDomainInput(name="one.example"), req(session), user(first))
    register_mail_domain(MailDomainInput(name="two.example"), req(session), user(second))
    assert [x["domain"] for x in list_mail_domains(req(session), user(first))["items"]] == ["one.example"]


def seed_active_domain(session, tenant, name="example.com"):
    now = datetime.now(timezone.utc)
    session.domain_claims[name] = SimpleNamespace(
        tenant_id=tenant, verification_token="unused", verification_status="verified",
        status="active", stalwart_domain_id="domain-stalwart-id", created_at=now, updated_at=now,
    )
    session.domain_rows[(tenant, name)] = SimpleNamespace(
        domain_name=name, verification_status="verified", status="active", verification_token="unused",
        stalwart_domain_id="domain-stalwart-id", created_at=now, updated_at=now,
    )


def test_mailbox_creation_requires_verified_domain_owned_by_tenant():
    tenant = uuid4()
    session = FakeSession()
    fake = FakeStalwart()
    seed_active_domain(session, uuid4())
    with pytest.raises(HTTPException) as exc:
        create_mailbox(MailboxInput(domain="example.com", local_part="alice",
            display_name="Alice", password="long-password-123"), req(session, fake), user(tenant))
    assert exc.value.status_code == 404
    assert fake.accounts == []


def test_mailbox_creation_persists_no_plaintext_password_and_uses_stalwart():
    tenant = uuid4()
    session = FakeSession()
    fake = FakeStalwart()
    seed_active_domain(session, tenant)
    result = create_mailbox(MailboxInput(domain="example.com", local_part="Alice",
        display_name="Alice Example", password="a-strong-test-password", quota_bytes=2097152),
        req(session, fake), user(tenant))
    assert result["email"] == "alice@example.com"
    assert result["status"] == "active"
    assert fake.accounts[0][3] == "a-strong-test-password"
    assert "a-strong-test-password" not in repr(session.calls)
    assert "a-strong-test-password" not in repr(result)
    assert session.mailbox_claims["alice@example.com"].status == "active"


def test_mailbox_email_is_globally_claimed():
    first, second = uuid4(), uuid4()
    session = FakeSession()
    fake = FakeStalwart()
    seed_active_domain(session, first)
    seed_active_domain(session, second, "example.org")
    create_mailbox(MailboxInput(domain="example.com", local_part="alice",
        display_name="Alice", password="a-strong-test-password"), req(session, fake), user(first))
    with pytest.raises(HTTPException) as exc:
        create_mailbox(MailboxInput(domain="example.com", local_part="alice",
            display_name="Alice", password="a-strong-test-password"), req(session, fake), user(second))
    assert exc.value.status_code == 404


def test_mailbox_password_reset_is_tenant_scoped():
    tenant, other = uuid4(), uuid4()
    session = FakeSession()
    fake = FakeStalwart()
    seed_active_domain(session, tenant)
    result = create_mailbox(MailboxInput(domain="example.com", local_part="alice",
        display_name="Alice", password="a-strong-test-password"), req(session, fake), user(tenant))
    with pytest.raises(HTTPException) as exc:
        reset_mailbox_password(result["mailbox_id"], MailboxPasswordInput(password="new-strong-password"),
            req(session, fake), user(other))
    assert exc.value.status_code == 404
    assert fake.password_resets == []


def test_owner_can_reset_mailbox_password_without_persisting_it():
    tenant = uuid4()
    session = FakeSession()
    fake = FakeStalwart()
    seed_active_domain(session, tenant)
    result = create_mailbox(MailboxInput(domain="example.com", local_part="alice",
        display_name="Alice", password="a-strong-test-password"), req(session, fake), user(tenant))
    reset = reset_mailbox_password(result["mailbox_id"],
        MailboxPasswordInput(password="new-strong-password"), req(session, fake), user(tenant))
    assert reset["password_updated"] is True
    assert fake.password_resets == [("account-stalwart-id", "new-strong-password")]


def test_mailbox_list_only_returns_current_tenant_partition():
    tenant, other = uuid4(), uuid4()
    session = FakeSession()
    fake = FakeStalwart()
    seed_active_domain(session, tenant)
    seed_active_domain(session, other, "other.example")
    create_mailbox(MailboxInput(domain="example.com", local_part="alice",
        display_name="Alice", password="a-strong-test-password"), req(session, fake), user(tenant))
    create_mailbox(MailboxInput(domain="other.example", local_part="bob",
        display_name="Bob", password="a-strong-test-password"), req(session, fake), user(other))
    items = list_mailboxes(req(session), user=user(tenant))["items"]
    assert [item["email"] for item in items] == ["alice@example.com"]



def test_reregistering_same_domain_preserves_verified_stalwart_mapping():
    tenant = uuid4()
    session = FakeSession()
    fake = FakeStalwart()
    register_mail_domain(MailDomainInput(name="example.com"), req(session), user(tenant))
    registration_claim = session.domain_claims["example.com"]
    registration_claim.status = "active"
    registration_claim.verification_status = "verified"
    registration_claim.stalwart_domain_id = "domain-stalwart-id"
    first_token = registration_claim.verification_token
    result = register_mail_domain(MailDomainInput(name="example.com"), req(session, fake), user(tenant))
    row = session.domain_rows[(tenant, "example.com")]
    assert result["status"] == "active"
    assert result["verification"]["record_value"] == "vytron-verification=" + first_token
    assert row.status == "active"
    assert row.stalwart_domain_id == "domain-stalwart-id"


def test_mailbox_creation_issues_scoped_sync_key_and_encrypts_it():
    tenant = uuid4()
    session = FakeSession()
    fake = FakeStalwart()
    seed_active_domain(session, tenant)
    result = create_mailbox(MailboxInput(domain="example.com", local_part="sync",
        display_name="Sync Mailbox", password="a-strong-test-password"),
        req(session, fake), user(tenant))
    mailbox_id = UUID(result["mailbox_id"])
    credential = session.sync_credentials[(tenant, mailbox_id)]
    assert result["shared_inbox_sync"] == "enabled"
    assert fake.sync_keys == [("account-stalwart-id", mailbox_id)]
    assert credential.api_key_id == "mail-sync-key-id"
    assert credential.api_key_cipher != "API_secret_for_mail_sync"
    assert Fernet(__import__("os").environ["VYTRON_MAIL_SYNC_KEY"].encode()).decrypt(
        credential.api_key_cipher.encode()
    ).decode() == "API_secret_for_mail_sync"
    assert session.sync_registry[0][0] == mailbox_id.int % 16


def test_stalwart_can_create_read_only_api_key_for_target_mailbox():
    captured = []
    responses = [
        {"methodResponses":[["x:ApiKey/query",{"ids":[]},"vytron"]]},
        {"methodResponses":[["x:ApiKey/set",{"created":{"new1":{"id":"key-1","secret":"API_secret"}}},"vytron"]]},
    ]
    class Response:
        def __init__(self, body): self.body = body
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self, _limit): return json.dumps(self.body).encode()
    def opener(request, timeout):
        captured.append(json.loads(request.data)["methodCalls"][0][1])
        return Response(responses.pop(0))
    client = StalwartJmapClient("https://mail.example.test","management-secret",opener=opener)
    key_id, secret = client.ensure_mail_sync_api_key("stalwart-account-7", uuid4())
    assert (key_id,secret) == ("key-1","API_secret")
    create = captured[-1]
    assert create["accountId"] == "stalwart-account-7"
    assert create["create"]["new1"]["permissions"]["@type"] == "Replace"
    permissions = create["create"]["new1"]["permissions"]["permissions"]
    assert permissions["jmapEmailGet"] is True
    assert permissions["jmapEmailQuery"] is True
    assert "jmapEmailUpdate" not in permissions
    assert "emailSend" not in permissions
