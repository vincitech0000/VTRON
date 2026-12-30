"""Public, signature-verified Resend webhook intake.

The tenant UUID selects an existing tenant-owned Resend provider configuration;
the Svix signature proves the sender possesses that tenant's signing secret.
No webhook event is forwarded to Kafka until verification and Cassandra
idempotency reservation both succeed.
"""
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request

from .campaign_dispatch import DispatchBlocked, reserve_verified_webhook_event
from .campaign_email_resend import create_tenant_resend_email_adapter
from .campaign_secrets import EnvironmentCampaignSecretResolver


router = APIRouter()
MAX_RESEND_WEBHOOK_BYTES = 1024 * 1024


@router.post("/webhooks/resend/{tenant_id}")
async def receive_resend_webhook(tenant_id: str, request: Request):
    try:
        tenant_uuid = UUID(tenant_id)
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail="Invalid tenant ID")

    raw_body = bytearray()
    async for chunk in request.stream():
        if not isinstance(chunk, bytes):
            raise HTTPException(status_code=400, detail="Invalid request body")
        if len(raw_body) + len(chunk) > MAX_RESEND_WEBHOOK_BYTES:
            raise HTTPException(status_code=413, detail="Webhook body is too large")
        raw_body.extend(chunk)
    if not raw_body:
        raise HTTPException(status_code=400, detail="Webhook body is empty")

    session = getattr(request.app.state, "cassandra_session", None)
    if session is None:
        raise HTTPException(status_code=503, detail="Webhook storage is unavailable")

    try:
        adapter = create_tenant_resend_email_adapter(
            session, tenant_uuid, EnvironmentCampaignSecretResolver()
        )
    except DispatchBlocked as exc:
        # The endpoint is public, but configuration is tenant-owned and must
        # exist before any webhook can be authenticated or accepted.
        raise HTTPException(
            status_code=503,
            detail="Resend webhook is not configured for this tenant",
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="Resend provider configuration is unavailable"
        ) from exc

    try:
        event = adapter.verify_webhook(dict(request.headers), bytes(raw_body))
    except DispatchBlocked as exc:
        raise HTTPException(
            status_code=401, detail="Resend webhook signature or payload is invalid"
        ) from exc

    if event is None:
        return {"accepted": True, "ignored": True, "duplicate": False}

    try:
        created = reserve_verified_webhook_event(
            session, tenant_uuid, "resend", event
        )
    except Exception as exc:
        # Returning 5xx asks Resend to retry; no success is claimed before the
        # verified event and its outbox record are safely reserved.
        raise HTTPException(
            status_code=503, detail="Could not persist Resend webhook event"
        ) from exc

    return {
        "accepted": True,
        "ignored": False,
        "duplicate": not created,
        "provider_event_id": event.provider_event_id,
    }
