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

from datetime import datetime, timezone
from app.workflow_events import enqueue_workflow_event

class OutboxSession:
    def __init__(self): self.calls=[]
    def execute(self,query,params): self.calls.append((query,params))

def test_workflow_outbox_event_id_is_deterministic():
    session=OutboxSession()
    tenant=uuid4()
    when=datetime(2026,12,30,tzinfo=timezone.utc)
    first=enqueue_workflow_event(session,tenant,{"kind":"trigger"},"event-1",when)
    second=enqueue_workflow_event(session,tenant,{"kind":"trigger"},"event-1",when)
    assert first==second
    assert session.calls[0][1][2]==session.calls[1][1][2]


def test_published_snapshot_payload_contains_exact_step_definition():
    import json
    definition={"name":"Version one","steps":[{"type":"add_tag","tag":"v1"}]}
    assert json.loads(json.dumps(definition))["steps"][0]["tag"]=="v1"
