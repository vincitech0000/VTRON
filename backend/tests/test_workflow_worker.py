from app.workflow_worker import evaluate_condition, field_value, stable_id
from uuid import uuid4

def test_condition_reads_nested_event_fields():
    payload={"contact":{"status":"new"}}
    assert field_value(payload,"contact.status")=="new"
    assert evaluate_condition({"field":"contact.status","operator":"equals","value":"new"},payload)

def test_condition_supports_contains_and_exists():
    payload={"tags":["lead","vip"],"email":"a@example.com"}
    assert evaluate_condition({"field":"tags","operator":"contains","value":"vip"},payload)
    assert evaluate_condition({"field":"email","operator":"exists"},payload)

def test_workflow_action_ids_are_stable_for_redelivery():
    run_id=uuid4()
    assert stable_id(run_id,"step-1")==stable_id(run_id,"step-1")
    assert stable_id(run_id,"step-1")!=stable_id(run_id,"step-2")
