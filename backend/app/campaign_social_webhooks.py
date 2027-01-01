"""Provider-native webhook verification and normalization for social campaigns.

These helpers are separate from the existing WA@Inbox webhook routes.
Telegram updates are inbound events, not delivery receipts.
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
    signature = _header(headers, "X-Hub-Signature-256")
    if not app_secret or not body or not signature.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature[7:].casefold())


def meta_webhook_challenge(verify_token: str, supplied_token: str, challenge: str) -> str:
    if not verify_token or not supplied_token or not challenge:
        raise DispatchBlocked("Meta webhook verification token is missing")
    if not hmac.compare_digest(verify_token, supplied_token):
        raise DispatchBlocked("Meta webhook verification token is invalid")
    return challenge


def parse_meta_delivery_events(body: bytes) -> list[VerifiedDeliveryEvent]:
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DispatchBlocked("Meta webhook body is not valid UTF-8 JSON") from exc
    if not isinstance(payload, dict) or payload.get("object") != "whatsapp_business_account":
        raise DispatchBlocked("Meta webhook object is invalid")
    events: list[VerifiedDeliveryEvent] = []
    for entry in payload.get("entry", []):
        if not isinstance(entry, dict):
            continue
        for change in entry.get("changes", []):
            if not isinstance(change, dict):
                continue
            value = change.get("value") or {}
            if not isinstance(value, dict):
                continue
            for status in value.get("statuses", []):
                if not isinstance(status, dict):
                    continue
                message_id = str(status.get("id") or "").strip()
                state = str(status.get("status") or "").strip().casefold()
                timestamp = str(status.get("timestamp") or "").strip()
                if not message_id or state not in {"sent", "delivered", "read", "failed"}:
                    continue
                try:
                    occurred_at = datetime.fromtimestamp(int(timestamp), tz=timezone.utc)
                except (TypeError, ValueError, OverflowError, OSError) as exc:
                    raise DispatchBlocked("Meta status callback timestamp is invalid") from exc
                canonical = json.dumps(status, sort_keys=True, separators=(",", ":")).encode("utf-8")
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
    supplied = _header(headers, "X-Telegram-Bot-Api-Secret-Token")
    if not expected_secret or not supplied or not hmac.compare_digest(expected_secret, supplied):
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
    update_id = update.get("update_id")
    if not isinstance(update_id, int):
        raise DispatchBlocked("Telegram update ID is missing")
    return str(update_id)
