"""Signature-verified Meta WhatsApp status webhook intake.

This route never handles WA@Inbox traffic and never sends a message. Meta
status callbacks are persisted as delivery events and, when they contain a
valid signed VYTRON correlation token, resolve the corresponding ambiguous
campaign attempt.
"""
import os
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse

from .campaign_dispatch import DispatchBlocked, reserve_verified_webhook_event
from .campaign_social_webhooks import (
    meta_webhook_challenge,
    parse_meta_delivery_events,
    verify_meta_signature,
)
from .campaign_provider_reconciliation import correlate_meta_delivery_event

router = APIRouter()
MAX_META_WEBHOOK_BYTES = 1024 * 1024


@router.get("/webhooks/meta/whatsapp/{tenant_id}")
def verify_meta_whatsapp_webhook(
    tenant_id: str,
    request: Request,
):
    try:
        UUID(tenant_id)
    except (TypeError, ValueError):
        raise HTTPException(400, "Invalid tenant id")
    if request.query_params.get("hub.mode") != "subscribe":
        raise HTTPException(400, "Unsupported Meta webhook verification mode")
    try:
        challenge = meta_webhook_challenge(
            os.getenv("VYTRON_META_WEBHOOK_VERIFY_TOKEN", ""),
            request.query_params.get("hub.verify_token", ""),
            request.query_params.get("hub.challenge", ""),
        )
    except DispatchBlocked as exc:
        raise HTTPException(403, str(exc)) from exc
    return PlainTextResponse(challenge)


@router.post("/webhooks/meta/whatsapp/{tenant_id}")
async def receive_meta_whatsapp_webhook(tenant_id: str, request: Request):
    try:
        tenant_uuid = UUID(tenant_id)
    except (TypeError, ValueError):
        raise HTTPException(400, "Invalid tenant id")
    app_secret = os.getenv("VYTRON_META_APP_SECRET", "")
    correlation_secret = os.getenv("VYTRON_PROVIDER_CORRELATION_SECRET", "")
    if not app_secret or len(correlation_secret) < 32:
        raise HTTPException(503, "Meta webhook verification is not configured")
    body = bytearray()
    async for chunk in request.stream():
        if not isinstance(chunk, bytes):
            raise HTTPException(400, "Invalid request body")
        if len(body) + len(chunk) > MAX_META_WEBHOOK_BYTES:
            raise HTTPException(413, "Meta webhook body is too large")
        body.extend(chunk)
    raw = bytes(body)
    if not raw:
        raise HTTPException(400, "Meta webhook body is empty")
    if not verify_meta_signature(app_secret, dict(request.headers), raw):
        raise HTTPException(401, "Meta webhook signature is invalid")
    try:
        events = parse_meta_delivery_events(raw)
    except DispatchBlocked as exc:
        raise HTTPException(400, str(exc)) from exc
    session = getattr(request.app.state, "cassandra_session", None)
    if session is None:
        raise HTTPException(503, "Webhook storage is unavailable")

    correlated = 0
    uncorrelated = 0
    for event in events:
        try:
            # Persist the signed provider event first. Re-running correlation on
            # duplicate callback delivery is intentional and idempotent.
            reserve_verified_webhook_event(session, tenant_uuid, "meta", event)
            result = correlate_meta_delivery_event(
                session, tenant_uuid, event, correlation_secret
            )
            if result.get("correlated"):
                correlated += 1
            else:
                uncorrelated += 1
        except DispatchBlocked as exc:
            # A valid Meta callback without our optional opaque token remains a
            # normal delivery event. A present but invalid token is not trusted.
            status = (event.raw_payload or {}).get("status") or {}
            if not status.get("biz_opaque_callback_data"):
                uncorrelated += 1
                continue
            raise HTTPException(503, "Meta status event could not be safely reconciled") from exc
        except Exception as exc:
            raise HTTPException(503, "Could not persist or reconcile Meta status event") from exc

    return {
        "accepted": True,
        "events": len(events),
        "correlated": correlated,
        "uncorrelated": uncorrelated,
        "automatic_retry": False,
    }
