from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.campaign_provider_config import (
    CampaignProviderInput,
    delete_campaign_provider,
    list_campaign_providers,
    load_tenant_provider_config,
    upsert_campaign_provider,
)


class Result:
    def __init__(self, row=None):
        self.row = row

    def one(self):
        return self.row


class Session:
    def __init__(self, rows=()):
        self.rows = iter(rows)
        self.calls = []

    def execute(self, query, params):
        self.calls.append((query, params))
        if query.startswith("SELECT"):
            if "campaign_provider_config_by_tenant" in query and "channel=%s" in query:
                return Result(next(self.rows, None))
            return list(self.rows)
        return Result()


def request_for(session):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))


def owner_user(tenant_id=None):
    return {"tenant_id": str(tenant_id or uuid4()), "user_id": str(uuid4()), "role": "owner"}


def test_provider_input_requires_external_reference_scheme():
    with pytest.raises(Exception):
        CampaignProviderInput(provider="example", credential_ref="plain-secret", enabled=True)


def test_tenant_provider_config_is_loaded_using_tenant_and_channel_partition():
    tenant = uuid4()
    row = SimpleNamespace(
        provider="example", credential_ref="vault://tenant-a/email",
        enabled=True, updated_at=datetime.now(timezone.utc),
    )
    session = Session([row])
    config = load_tenant_provider_config(session, tenant, "EMAIL")
    assert config["provider"] == "example"
    assert config["credential_ref"] == "vault://tenant-a/email"
    assert session.calls[0][1] == (tenant, "email")


def test_missing_tenant_provider_config_fails_closed():
    session = Session([None])
    assert load_tenant_provider_config(session, uuid4(), "email") is None


def test_owner_can_save_provider_without_exposing_secret_reference():
    tenant = uuid4()
    user = owner_user(tenant)
    session = Session()
    result = upsert_campaign_provider(
        "email",
        CampaignProviderInput(provider="example", credential_ref="vault://tenant-a/email", enabled=True),
        request_for(session),
        user,
    )
    assert result["dispatch_ready"] is False
    assert "credential_ref" not in result
    assert session.calls[0][1][0] == tenant
    assert session.calls[0][1][3] == "vault://tenant-a/email"


def test_provider_list_never_returns_credential_reference():
    row = SimpleNamespace(
        channel="email", provider="example", credential_ref="vault://tenant-a/email",
        enabled=True, updated_at=datetime.now(timezone.utc),
    )
    result = list_campaign_providers(request_for(Session([row])), owner_user())
    assert result["items"][0]["credential_configured"] is True
    assert "credential_ref" not in result["items"][0]


def test_provider_config_is_tenant_scoped_on_delete():
    tenant = uuid4()
    session = Session()
    result = delete_campaign_provider("telegram", request_for(session), owner_user(tenant))
    assert result["deleted"] is True
    assert session.calls[0][1] == (tenant, "telegram")


def test_unknown_channel_is_rejected():
    with pytest.raises(HTTPException) as exc:
        delete_campaign_provider("carrier-pigeon", request_for(Session()), owner_user())
    assert exc.value.status_code == 400
