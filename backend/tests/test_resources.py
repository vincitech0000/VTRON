import pytest
from fastapi import HTTPException
from app.resources import RESOURCE, _coerce

def test_extended_workspace_modules_are_registered():
    for name in ("task_templates", "canned_replies", "custom_fields", "pipelines", "automations"):
        assert name in RESOURCE

def test_json_fields_are_encoded_for_cassandra_text_columns():
    assert _coerce("stages_json", [{"name": "New"}]) == '[{"name": "New"}]'

def test_invalid_uuid_is_rejected_as_client_error():
    with pytest.raises(HTTPException) as exc:
        _coerce("default_assignee_id", "not-a-uuid")
    assert exc.value.status_code == 422

def test_task_sla_must_be_nonnegative():
    assert _coerce("due_in_minutes", "30") == 30
    with pytest.raises(HTTPException):
        _coerce("due_in_minutes", -1)

def test_iso_timestamp_is_parsed():
    value = _coerce("scheduled_at", "2026-12-30T12:00:00Z")
    assert value.tzinfo is not None
