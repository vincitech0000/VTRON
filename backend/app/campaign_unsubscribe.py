"""Signed, tenant-scoped one-click unsubscribe for campaign Email.

The token contains only tenant/contact UUIDs and an Email purpose marker; it is
signed with a server-only key. GET only verifies/displays. POST performs the
consent withdrawal, as required for one-click unsubscribe.
"""
import base64
import hashlib
import hmac
import json
import os
from datetime import datetime, timezone
from urllib.parse import quote, urlparse
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, Response

router = APIRouter()


def _secret() -> bytes:
    value = os.getenv("VYTRON_UNSUBSCRIBE_SECRET", "").strip()
    if len(value) < 32:
        raise HTTPException(503, "Campaign unsubscribe signing key is not configured")
    return value.encode("utf-8")


def _public_base_url() -> str:
    value = os.getenv("VYTRON_PUBLIC_BASE_URL", "").strip().rstrip("/")
    parsed = urlparse(value)
    if not parsed.scheme or not parsed.netloc or parsed.path not in {"", "/"} or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise HTTPException(503, "VYTRON_PUBLIC_BASE_URL must be a valid public origin")
    is_production = os.getenv("VYTRON_ENVIRONMENT", "").casefold() == "production"
    if is_production and parsed.scheme != "https":
        raise HTTPException(503, "Campaign unsubscribe URLs must use HTTPS in production")
    if parsed.scheme not in {"http", "https"}:
        raise HTTPException(503, "Campaign unsubscribe URL scheme is invalid")
    return value


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(value: str) -> bytes:
    if not value or len(value) > 2048:
        raise ValueError("invalid token segment")
    return base64.urlsafe_b64decode(value + ("=" * (-len(value) % 4)))


def create_unsubscribe_token(tenant_id: UUID, contact_id: UUID) -> str:
    payload = json.dumps(
        {"v": 1, "tenant_id": str(tenant_id), "contact_id": str(contact_id), "channel": "email"},
        separators=(",", ":"), sort_keys=True,
    ).encode("utf-8")
    encoded = _b64(payload)
    signature = hmac.new(_secret(), encoded.encode("ascii"), hashlib.sha256).digest()
    return encoded + "." + _b64(signature)


def verify_unsubscribe_token(token: str) -> tuple[UUID, UUID]:
    if not isinstance(token, str) or len(token) > 4096 or token.count(".") != 1:
        raise ValueError("invalid token")
    encoded, supplied_signature = token.split(".", 1)
    expected = hmac.new(_secret(), encoded.encode("ascii"), hashlib.sha256).digest()
    actual = _unb64(supplied_signature)
    if not hmac.compare_digest(expected, actual):
        raise ValueError("invalid signature")
    payload = json.loads(_unb64(encoded).decode("utf-8"))
    if (
        not isinstance(payload, dict)
        or payload.get("v") != 1
        or payload.get("channel") != "email"
        or set(payload) != {"v", "tenant_id", "contact_id", "channel"}
    ):
        raise ValueError("invalid token payload")
    return UUID(payload["tenant_id"]), UUID(payload["contact_id"])


def create_unsubscribe_url(tenant_id: UUID, contact_id: UUID) -> str:
    """RFC 8058 endpoint used in List-Unsubscribe header."""
    token = create_unsubscribe_token(tenant_id, contact_id)
    return _public_base_url() + "/v1/campaign-unsubscribe?token=" + quote(token, safe="._-")


def create_unsubscribe_page_url(tenant_id: UUID, contact_id: UUID) -> str:
    """Human-visible confirmation page URL."""
    token = create_unsubscribe_token(tenant_id, contact_id)
    return _public_base_url() + "/unsubscribe?token=" + quote(token, safe="._-")


@router.get("/campaign-unsubscribe/verify")
def verify_campaign_unsubscribe(token: str = Query(..., min_length=20, max_length=4096)):
    try:
        verify_unsubscribe_token(token)
    except (ValueError, TypeError, KeyError, HTTPException) as exc:
        if isinstance(exc, HTTPException):
            raise exc
        raise HTTPException(400, "Unsubscribe link is invalid or has been changed") from exc
    return {"valid": True, "channel": "email", "action": "confirm_unsubscribe"}


@router.post("/campaign-unsubscribe")
async def one_click_campaign_unsubscribe(request: Request, token: str = Query(..., min_length=20, max_length=4096)):
    """RFC 8058 POST endpoint. GET requests never mutate customer consent."""
    try:
        tenant_id, contact_id = verify_unsubscribe_token(token)
    except (ValueError, TypeError, KeyError, HTTPException) as exc:
        if isinstance(exc, HTTPException):
            raise exc
        raise HTTPException(400, "Unsubscribe link is invalid or has been changed") from exc

    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().casefold()
    body = await request.body()
    if content_type != "application/x-www-form-urlencoded" or body not in {
        b"List-Unsubscribe=One-Click",
        b"List-Unsubscribe%3DOne-Click",
    }:
        raise HTTPException(400, "One-click unsubscribe request body is invalid")

    session = request.app.state.cassandra_session
    contact = session.execute(
        "SELECT contact_id FROM contacts_by_tenant WHERE tenant_id=%s AND contact_id=%s",
        (tenant_id, contact_id),
    ).one()
    if not contact:
        # Do not reveal whether an ID in a signed link still exists.
        return Response(status_code=200)

    existing = session.execute(
        "SELECT consent_status FROM contact_channel_consent_by_contact "
        "WHERE tenant_id=%s AND contact_id=%s AND channel=%s",
        (tenant_id, contact_id, "email"),
    ).one()
    now = datetime.now(timezone.utc)
    if not existing:
        session.execute(
            "INSERT INTO contact_channel_consent_by_contact "
            "(tenant_id,contact_id,channel,consent_status,source,captured_at,revoked_at,updated_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
            (tenant_id,contact_id,"email","withdrawn","campaign_one_click_unsubscribe",None,now,now),
        )
    else:
        status = str(getattr(existing, "consent_status", "unknown") or "unknown").casefold()
        if status not in {"withdrawn", "denied"}:
            session.execute(
                "UPDATE contact_channel_consent_by_contact "
                "SET consent_status=%s,source=%s,revoked_at=%s,updated_at=%s "
                "WHERE tenant_id=%s AND contact_id=%s AND channel=%s IF consent_status=%s",
                ("withdrawn","campaign_one_click_unsubscribe",now,now,tenant_id,contact_id,"email",existing.consent_status),
            )
    return Response(status_code=200)


@router.get("/campaign-unsubscribe")
def campaign_unsubscribe_details(token: str = Query(..., min_length=20, max_length=4096)):
    try:
        tenant_id, contact_id = verify_unsubscribe_token(token)
    except (ValueError, TypeError, KeyError, HTTPException) as exc:
        if isinstance(exc, HTTPException):
            raise exc
        raise HTTPException(400, "Unsubscribe link is invalid or has been changed") from exc
    return {"valid": True, "channel": "email"}
