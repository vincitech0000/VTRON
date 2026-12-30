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
