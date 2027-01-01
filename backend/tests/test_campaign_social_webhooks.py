import hashlib
import hmac
import json
from datetime import datetime, timezone

import pytest

from app.campaign_dispatch import DispatchBlocked
from app.campaign_social_webhooks import (
    meta_webhook_challenge,
    parse_meta_delivery_events,
    telegram_update_event_id,
    verify_meta_signature,
    verify_telegram_webhook,
)


def test_meta_signature_uses_raw_body_and_constant_time_digest():
    body = b'{"object":"whatsapp_business_account"}'
    digest = hmac.new(b"app-secret", body, hashlib.sha256).hexdigest()
    headers = {"X-Hub-Signature-256": "sha256=" + digest}
    assert verify_meta_signature("app-secret", headers, body)
    assert not verify_meta_signature("wrong-secret", headers, body)
    assert not verify_meta_signature("app-secret", headers, body + b" ")


def test_meta_signature_rejects_missing_or_malformed_signature():
    assert not verify_meta_signature("secret", {}, b"payload")
    assert not verify_meta_signature("secret", {"X-Hub-Signature-256": "bad"}, b"payload")


def test_meta_get_challenge_requires_exact_verify_token():
    assert meta_webhook_challenge("verify-me", "verify-me", "challenge") == "challenge"
    with pytest.raises(DispatchBlocked, match="invalid"):
        meta_webhook_challenge("verify-me", "wrong", "challenge")


def test_meta_status_callback_normalizes_and_deduplicates_event_identity():
    body = json.dumps({
        "object": "whatsapp_business_account",
        "entry": [{
            "changes": [{
                "value": {
                    "metadata": {"phone_number_id": "123"},
                    "statuses": [{
                        "id": "wamid.test-1",
                        "status": "delivered",
                        "timestamp": "1800000000",
                        "recipient_id": "15551234567",
                    }],
                }
            }]
        }]
    }).encode()
    events = parse_meta_delivery_events(body)
    assert len(events) == 1
    assert events[0].provider_message_id == "wamid.test-1"
    assert events[0].event_type == "delivered"
    assert events[0].occurred_at == datetime.fromtimestamp(1800000000, tz=timezone.utc)
    assert events[0].provider_event_id == parse_meta_delivery_events(body)[0].provider_event_id


def test_meta_parser_ignores_inbound_message_payloads():
    body = b'{"object":"whatsapp_business_account","entry":[{"changes":[{"value":{"messages":[{"id":"wamid.inbound"}]}}]}]}'
    assert parse_meta_delivery_events(body) == []


@pytest.mark.parametrize("body", [b"not-json", b"\xff"])
def test_meta_parser_rejects_malformed_payload(body):
    with pytest.raises(DispatchBlocked, match="UTF-8 JSON"):
        parse_meta_delivery_events(body)


def test_telegram_webhook_requires_secret_header_and_valid_update():
    body = b'{"update_id":42,"message":{"message_id":9}}'
    update = verify_telegram_webhook(
        "bot-secret",
        {"X-Telegram-Bot-Api-Secret-Token": "bot-secret"},
        body,
    )
    assert update["update_id"] == 42
    assert telegram_update_event_id(update) == "42"


def test_telegram_webhook_rejects_wrong_secret_and_invalid_payload():
    with pytest.raises(DispatchBlocked, match="secret verification"):
        verify_telegram_webhook("bot-secret", {}, b'{"update_id":1}')
    with pytest.raises(DispatchBlocked, match="valid UTF-8 JSON"):
        verify_telegram_webhook(
            "bot-secret",
            {"X-Telegram-Bot-Api-Secret-Token": "bot-secret"},
            b"not-json",
        )


def test_telegram_updates_are_not_misrepresented_as_delivery_callbacks():
    update = {"update_id": 7, "message": {"message_id": 10}}
    assert telegram_update_event_id(update) == "7"
