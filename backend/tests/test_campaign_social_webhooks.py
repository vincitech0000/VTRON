import hashlib
import hmac
import json
from datetime import datetime, timezone

import pytest

from app.campaign_dispatch import DispatchBlocked
from app.campaign_social_webhooks import (
    meta_webhook_challenge,
    parse_meta_delivery_events,
    verify_meta_signature,
)


def test_meta_signature_uses_raw_body():
    body = b'{"object":"whatsapp_business_account"}'
    digest = hmac.new(b"app-secret", body, hashlib.sha256).hexdigest()
    assert verify_meta_signature("app-secret", {"X-Hub-Signature-256": "sha256=" + digest}, body)
    assert not verify_meta_signature("wrong", {"X-Hub-Signature-256": "sha256=" + digest}, body)
    assert not verify_meta_signature("app-secret", {"X-Hub-Signature-256": "sha256=" + digest}, body + b" ")


def test_meta_challenge_requires_configured_verify_token():
    assert meta_webhook_challenge("configured", "configured", "challenge") == "challenge"
    with pytest.raises(DispatchBlocked):
        meta_webhook_challenge("configured", "wrong", "challenge")


def test_meta_status_parser_preserves_opaque_correlation_token():
    token = "v1.signed-token"
    body = json.dumps({
        "object": "whatsapp_business_account",
        "entry": [{"changes": [{"value": {
            "metadata": {"phone_number_id": "123"},
            "statuses": [{
                "id": "wamid.123", "status": "delivered",
                "timestamp": "1800000000", "biz_opaque_callback_data": token,
            }],
        }}]}],
    }).encode()
    events = parse_meta_delivery_events(body)
    assert len(events) == 1
    assert events[0].provider_message_id == "wamid.123"
    assert events[0].raw_payload["status"]["biz_opaque_callback_data"] == token
    assert events[0].occurred_at == datetime.fromtimestamp(1800000000, tz=timezone.utc)


def test_meta_parser_ignores_inbound_message_only_payloads():
    body = b'{"object":"whatsapp_business_account","entry":[{"changes":[{"value":{"messages":[{"id":"wamid.inbound"}]}}]}]}'
    assert parse_meta_delivery_events(body) == []


@pytest.mark.parametrize("body", [b"not-json", b"\xff", b'{"object":"other"}'])
def test_meta_parser_rejects_invalid_provider_payload(body):
    with pytest.raises(DispatchBlocked):
        parse_meta_delivery_events(body)
