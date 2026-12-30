import pytest
from fastapi import HTTPException
from app.workflows import _validate_steps

def test_nested_condition_branches_validate_supported_actions():
    _validate_steps([{"type":"condition","field":"contact.status","operator":"equals","value":"new","then_steps":[{"type":"add_tag","tag":"new"}],"else_steps":[{"type":"send_notification","message":"No match"}]}])

def test_wait_is_not_allowed_inside_condition_branch():
    with pytest.raises(HTTPException) as exc:
        _validate_steps([{"type":"condition","then_steps":[{"type":"wait","seconds":5}]}])
    assert exc.value.status_code==422


def test_workflow_run_id_parser_rejects_invalid_ids():
    from app.workflows import _run_ids
    with pytest.raises(HTTPException) as exc:
        _run_ids("not-a-uuid", "also-not-a-uuid")
    assert exc.value.status_code == 400
