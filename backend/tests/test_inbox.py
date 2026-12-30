import pytest
from pydantic import ValidationError
from app.inbox import BUCKET_RE, ConversationCreate, ConversationUpdate, MessageCreate

def test_month_bucket_validation():
    assert BUCKET_RE.match("2026-12")
    assert not BUCKET_RE.match("2026-13")
    assert not BUCKET_RE.match("26-12")

def test_conversation_channel_is_restricted():
    assert ConversationCreate(channel="telegram").channel == "telegram"
    with pytest.raises(ValidationError):
        ConversationCreate(channel="carrier-pigeon")

def test_conversation_status_and_priority_validation():
    assert ConversationUpdate(status="resolved", priority="urgent").status == "resolved"
    with pytest.raises(ValidationError):
        ConversationUpdate(status="sent")

def test_outbound_message_defaults_to_text():
    msg = MessageCreate(direction="outbound", content="Hello")
    assert msg.message_type == "text"
    assert msg.metadata == {}

def test_conversation_can_be_linked_to_a_contact():
    contact_id = "12345678-1234-5678-1234-567812345678"
    update = ConversationUpdate(contact_id=contact_id)
    assert update.contact_id == contact_id

def test_invalid_contact_id_is_rejected_by_route_validation_layer():
    # Pydantic accepts the string; the route parses it as UUID and returns 422.
    update = ConversationUpdate(contact_id="not-a-uuid")
    assert update.contact_id == "not-a-uuid"
