"""Provider-native webhook verification and normalization for social campaigns.

These helpers are deliberately separate from the existing WA@Inbox webhook
routes. They do not enable sending: WhatsApp and Telegram sends have no
provider-enforced idempotency key, so ambiguous send outcomes must remain
unretried until the durable attempt/reconciliation workflow is installed.
"""
import hashlib
import hmac
import json
from datetime import datetime, timezone
from typing import Any

from .campaign_dispatch import DispatchBlocked, VerifiedDeliveryEvent


def _header(headers: dict[str, str], name: str) -> str:
    return next(
        (str(value).strip() for key, value in headers.items()
         if str(key).casefold() == name.casefold()),
        "",
    )


def verify_meta_signature(app_secret: str, headers: dict[str, str], body: bytes) -> bool:
    """Verify Meta X-Hub-Signature-256 over the exact raw request bytes."""
    signature = _header(headers, "X-Hub-Signature-256")
    if not app_secret or not body or not signature.startswith("sha256="):
        return False
    expected = hmac.new(
        app_secret.encode("utf-8"), body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, signature[7:].casefold())


def meta_webhook_challenge(
    verify_token: str, supplied_token: str, challenge: str
) -> str:
    """Return Meta's challenge only when the configured token matches."""
    if not verify_token or not supplied_token or not challenge:
        raise DispatchBlocked("Meta webhook verification token is missing")
    if not hmac.compare_digest(verify_token, supplied_token):
        raise DispatchBlocked("Meta webhook verification token is invalid")
    return challenge


def parse_meta_delivery_events(body: bytes) -> list[VerifiedDeliveryEvent]:
    """Normalize WhatsApp Cloud API status callbacks; ignore inbound messages."""
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DispatchBlocked("Meta webhook body is not valid UTF-8 JSON") from exc
    events: list[VerifiedDeliveryEvent] = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value") or {}
            for status in value.get("statuses", []):
                message_id = str(status.get("id") or "").strip()
                state = str(status.get("status") or "").strip().casefold()
                timestamp = str(status.get("timestamp") or "").strip()
                if not message_id or state not in {"sent", "delivered", "read", "failed"}:
                    continue
                try:
                    occurred_at = datetime.fromtimestamp(int(timestamp), tz=timezone.utc)
                except (TypeError, ValueError, OverflowError, OSError) as exc:
                    raise DispatchBlocked("Meta status callback timestamp is invalid") from exc
                # Meta does not provide a universal event ID. Hash the canonical
                # status object to make duplicate callback ingestion deterministic.
                canonical = json.dumps(
                    status, sort_keys=True, separators=(",", ":")
                ).encode("utf-8")
                event_id = hashlib.sha256(canonical).hexdigest()
                events.append(VerifiedDeliveryEvent(
                    provider_event_id=event_id,
                    provider_message_id=message_id,
                    event_type=state,
                    occurred_at=occurred_at,
                    raw_payload={"status": status, "metadata": value.get("metadata", {})},
                ))
    return events


def verify_telegram_webhook(
    expected_secret: str, headers: dict[str, str], body: bytes
) -> dict[str, Any]:
    """Authenticate a Telegram webhook and return its parsed update.

    Telegram's Bot API does not send message-delivery status callbacks. This
    function authenticates inbound updates only; it must not be used to mark a
    campaign dispatch as delivered.
    """
    supplied = _header(headers, "X-Telegram-Bot-Api-Secret-Token")
    if not expected_secret or not supplied or not hmac.compare_digest(
        expected_secret, supplied
    ):
        raise DispatchBlocked("Telegram webhook secret verification failed")
    if not body:
        raise DispatchBlocked("Telegram webhook body is empty")
    try:
        update = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DispatchBlocked("Telegram webhook body is not valid UTF-8 JSON") from exc
    if not isinstance(update, dict) or not isinstance(update.get("update_id"), int):
        raise DispatchBlocked("Telegram webhook update is invalid")
    return update


def telegram_update_event_id(update: dict[str, Any]) -> str:
    """Stable deduplication ID for one authenticated Telegram update."""
    update_id = update.get("update_id")
    if not isinstance(update_id, int):
        raise DispatchBlocked("Telegram update ID is missing")
    return str(update_id)
