import pytest
from uuid import uuid4

from app.campaign_dispatch import DispatchBlocked
from app.campaign_secrets import (
    EnvironmentCampaignSecretResolver,
    resolve_campaign_provider_secret,
)


def test_environment_secret_is_resolved_from_tenant_scoped_variable(monkeypatch):
    tenant = uuid4()
    env_name = f"VYTRON_TENANT_SECRET_{tenant.hex.upper()}_EMAIL_API_KEY"
    monkeypatch.setenv(env_name, "secret-value")
    reference = f"env://{tenant}/EMAIL_API_KEY"
    assert resolve_campaign_provider_secret(
        tenant, reference, EnvironmentCampaignSecretResolver()
    ) == "secret-value"


def test_environment_secret_rejects_reference_for_another_tenant(monkeypatch):
    tenant, other = uuid4(), uuid4()
    monkeypatch.setenv(
        f"VYTRON_TENANT_SECRET_{other.hex.upper()}_EMAIL_API_KEY",
        "secret-value",
    )
    with pytest.raises(DispatchBlocked, match="does not belong"):
        EnvironmentCampaignSecretResolver().resolve(
            tenant, f"env://{other}/EMAIL_API_KEY"
        )


def test_environment_secret_fails_closed_when_missing(monkeypatch):
    tenant = uuid4()
    monkeypatch.delenv(
        f"VYTRON_TENANT_SECRET_{tenant.hex.upper()}_EMAIL_API_KEY",
        raising=False,
    )
    with pytest.raises(DispatchBlocked, match="unavailable"):
        EnvironmentCampaignSecretResolver().resolve(
            tenant, f"env://{tenant}/EMAIL_API_KEY"
        )


def test_environment_secret_resolver_does_not_claim_vault_support():
    tenant = uuid4()
    with pytest.raises(DispatchBlocked, match="No resolver is installed"):
        EnvironmentCampaignSecretResolver().resolve(
            tenant, "vault://tenant-a/email"
        )


def test_secret_resolution_wrapper_rejects_empty_secret():
    class EmptyResolver:
        def resolve(self, tenant_id, credential_ref):
            return ""

    with pytest.raises(DispatchBlocked, match="could not be resolved"):
        resolve_campaign_provider_secret(uuid4(), "secret://provider/key", EmptyResolver())
