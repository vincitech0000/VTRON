"""Tenant-bound secret resolution primitives for campaign providers.

Only the tenant-bound env:// form has a built-in resolver. Vault/secret URIs
require an injected provider-specific secret-manager client and fail closed.
"""
import os
import re
from typing import Protocol
from uuid import UUID

from .campaign_dispatch import DispatchBlocked


class CampaignSecretResolver(Protocol):
    def resolve(self, tenant_id: UUID, credential_ref: str) -> str:
        """Resolve a tenant-owned reference to secret material at runtime."""
        ...


class EnvironmentCampaignSecretResolver:
    """Resolve env://<tenant-uuid>/<alias> to a tenant-specific env variable."""

    _pattern = re.compile(
        r"^env://(?P<tenant>[0-9a-fA-F-]{36})/(?P<alias>[A-Za-z][A-Za-z0-9_]{0,79})$"
    )

    def resolve(self, tenant_id: UUID, credential_ref: str) -> str:
        match = self._pattern.fullmatch(credential_ref or "")
        if not match:
            raise DispatchBlocked("No resolver is installed for this credential reference")
        try:
            reference_tenant = UUID(match.group("tenant"))
        except ValueError as exc:
            raise DispatchBlocked("Credential reference is invalid") from exc
        if reference_tenant != tenant_id:
            raise DispatchBlocked("Credential reference does not belong to this tenant")
        alias = match.group("alias").upper()
        environment_key = f"VYTRON_TENANT_SECRET_{tenant_id.hex.upper()}_{alias}"
        value = os.getenv(environment_key, "")
        if not value:
            raise DispatchBlocked("Configured tenant credential is unavailable")
        return value


def resolve_campaign_provider_secret(
    tenant_id: UUID,
    credential_ref: str,
    resolver: CampaignSecretResolver,
) -> str:
    """Resolve a configured reference without logging or returning it elsewhere."""
    if not credential_ref:
        raise DispatchBlocked("Campaign provider credential is not configured")
    secret = resolver.resolve(tenant_id, credential_ref)
    if not isinstance(secret, str) or not secret:
        raise DispatchBlocked("Campaign provider credential could not be resolved")
    return secret
