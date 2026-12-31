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


from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4
from app.workflows import workflow_worker_status


class WorkerStatusSession:
    def __init__(self, heartbeat, lease):
        self.heartbeat = heartbeat
        self.lease = lease
        self.calls = []

    def execute(self, query, params):
        self.calls.append((query, params))
        if "workflow_worker_heartbeat_by_environment" in query:
            return SimpleNamespace(one=lambda: self.heartbeat)
        if "workflow_scheduler_leases_by_name" in query:
            return SimpleNamespace(one=lambda: self.lease)
        raise AssertionError("Unexpected query")


def test_workflow_worker_status_requires_fresh_heartbeat_and_active_lease(monkeypatch):
    monkeypatch.setenv("VYTRON_ENVIRONMENT_ID", "staging")
    now = datetime.now(timezone.utc)
    heartbeat = SimpleNamespace(
        worker_id="worker-1",
        last_seen_at=now,
        last_success_at=now,
        last_error_code=None,
    )
    lease = SimpleNamespace(
        worker_id="worker-1",
        lease_until=now + timedelta(seconds=20),
        updated_at=now,
    )
    session = WorkerStatusSession(heartbeat, lease)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))
    result = workflow_worker_status(request, user={"tenant_id": str(uuid4()), "role": "owner"})
    assert result["status"] == "ready"
    assert result["heartbeat"]["fresh"] is True
    assert result["scheduler_lease"]["active"] is True
    assert session.calls[0][1] == ("staging",)


def test_workflow_worker_status_degrades_for_stale_heartbeat_or_worker_error(monkeypatch):
    monkeypatch.setenv("VYTRON_ENVIRONMENT_ID", "staging")
    old = datetime.now(timezone.utc) - timedelta(minutes=10)
    heartbeat = SimpleNamespace(
        worker_id="worker-1",
        last_seen_at=old,
        last_success_at=old,
        last_error_code="TimeoutError",
    )
    lease = SimpleNamespace(
        worker_id="worker-1",
        lease_until=datetime.now(timezone.utc) + timedelta(seconds=20),
        updated_at=old,
    )
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        cassandra_session=WorkerStatusSession(heartbeat, lease)
    )))
    result = workflow_worker_status(request, user={"tenant_id": str(uuid4()), "role": "owner"})
    assert result["status"] == "degraded"
    assert result["heartbeat"]["fresh"] is False
    assert result["heartbeat"]["last_error_code"] == "TimeoutError"


def test_workflow_worker_status_degrades_when_scheduler_lease_is_missing(monkeypatch):
    monkeypatch.setenv("VYTRON_ENVIRONMENT_ID", "staging")
    now = datetime.now(timezone.utc)
    heartbeat = SimpleNamespace(
        worker_id="worker-1", last_seen_at=now, last_success_at=now, last_error_code=None
    )
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        cassandra_session=WorkerStatusSession(heartbeat, None)
    )))
    result = workflow_worker_status(request, user={"tenant_id": str(uuid4()), "role": "owner"})
    assert result["status"] == "degraded"
    assert result["scheduler_lease"]["active"] is False
