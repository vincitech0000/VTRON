"""Owner-managed, tenant-isolated campaign provider configuration.

Only secret references are persisted. Secret values must be resolved by a
separate secret-manager integration at runtime; this module never accepts or
returns credential material.
"""
from datetime import datetime, timezone
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from .auth import owner

router = APIRouter()
CHANNELS = {"whatsapp", "telegram", "email", "sms"}


class CampaignProviderInput(BaseModel):
    provider: str = Field(min_length=2, max_length=80, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")
    credential_ref: str = Field(min_length=1, max_length=240, pattern=r"^(?:(?:secret|vault)://[A-Za-z0-9][A-Za-z0-9._:/-]*|env://[0-9a-fA-F-]{36}/[A-Za-z][A-Za-z0-9_]{0,79})$")
    enabled: bool = False


def _tenant(user):
    return UUID(user["tenant_id"])


def _channel(value: str):
    normalized = value.casefold()
    if normalized not in CHANNELS:
        raise HTTPException(400, "Unsupported campaign channel")
    return normalized


def _public_config(row):
    return {
        "channel": row.channel,
        "provider": row.provider,
        "enabled": bool(row.enabled),
        "credential_configured": bool(row.credential_ref),
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def load_tenant_provider_config(session, tenant_id: UUID, channel: str):
    """Internal lookup for a future sender; callers must resolve refs securely."""
    normalized = _channel(channel)
    row = session.execute(
        "SELECT provider,credential_ref,enabled,updated_at FROM campaign_provider_config_by_tenant "
        "WHERE tenant_id=%s AND channel=%s",
        (tenant_id, normalized),
    ).one()
    if not row:
        return None
    return {
        "provider": row.provider,
        "credential_ref": row.credential_ref,
        "enabled": bool(row.enabled),
        "updated_at": row.updated_at,
    }


@router.get("/campaign-providers")
def list_campaign_providers(request: Request, user=Depends(owner)):
    tenant_id = _tenant(user)
    rows = request.app.state.cassandra_session.execute(
        "SELECT channel,provider,credential_ref,enabled,updated_at "
        "FROM campaign_provider_config_by_tenant WHERE tenant_id=%s",
        (tenant_id,),
    )
    return {"items": [_public_config(row) for row in rows]}


@router.put("/campaign-providers/{channel}")
def upsert_campaign_provider(channel: str, body: CampaignProviderInput, request: Request, user=Depends(owner)):
    normalized = _channel(channel)
    if body.enabled and not body.credential_ref:
        raise HTTPException(422, "An external credential reference is required before enabling a provider")
    tenant_id = _tenant(user)
    now = datetime.now(timezone.utc)
    request.app.state.cassandra_session.execute(
        "INSERT INTO campaign_provider_config_by_tenant "
        "(tenant_id,channel,provider,credential_ref,enabled,updated_by,updated_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s)",
        (tenant_id, normalized, body.provider, body.credential_ref, body.enabled, UUID(user["user_id"]), now),
    )
    return {
        "channel": normalized,
        "provider": body.provider,
        "enabled": body.enabled,
        "credential_configured": True,
        "updated_at": now.isoformat(),
        "dispatch_ready": False,
        "notice": "Configuration saved. Sending remains disabled until a compatible adapter and secure secret resolver are installed.",
    }


@router.delete("/campaign-providers/{channel}")
def delete_campaign_provider(channel: str, request: Request, user=Depends(owner)):
    normalized = _channel(channel)
    tenant_id = _tenant(user)
    request.app.state.cassandra_session.execute(
        "DELETE FROM campaign_provider_config_by_tenant WHERE tenant_id=%s AND channel=%s",
        (tenant_id, normalized),
    )
    return {"channel": normalized, "deleted": True}
