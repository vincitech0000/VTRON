from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
import smtplib

from fastapi import HTTPException

from app.analytics import (
    list_analytics_report_delivery_audit,
    list_analytics_report_runs,
    record_report_audit_event,
    report_delivery_error_code,
    retry_analytics_report_run,
)
import app.analytics_report_worker as worker


class Rows:
    def __init__(self, rows=None, one=None):
        self.rows = rows or []
        self._one = one

    def __iter__(self):
        return iter(self.rows)

    def one(self):
        return self._one


class HistorySession:
    def __init__(self, rows=None):
        self.calls = []
        self.rows = rows or []

    def execute(self, query, params=None):
        self.calls.append((query, params))
        return Rows(self.rows)


def request(session):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))


def test_report_run_history_is_tenant_scoped_and_serializes_metadata():
    tenant_id = uuid4()
    started = datetime(2026, 12, 30, 10, tzinfo=timezone.utc)
    run = SimpleNamespace(
        run_id=uuid4(), report_id=uuid4(), report_name="Weekly report",
        report_type="overview", trigger_type="scheduled",
        scheduled_for=started, period_start=date(2026, 12, 21),
        period_end=date(2026, 12, 27), status="sent", attempt_count=1,
        recipient_count=2, error_code=None, started_at=started,
        completed_at=started,
    )
    session = HistorySession([run])
    result = list_analytics_report_runs(
        request(session), months=1, limit=20, user={"tenant_id": str(tenant_id)}
    )
    assert len(result["items"]) == 1
    assert result["items"][0]["report_name"] == "Weekly report"
    assert result["items"][0]["recipient_count"] == 2
    query, params = session.calls[0]
    assert "analytics_report_runs_by_tenant_month" in query
    assert params[0] == tenant_id
    assert params[1].day == 1
    assert params[2] == 20


def test_report_delivery_audit_is_tenant_scoped_and_has_no_recipient_address_field():
    tenant_id = uuid4()
    occurred = datetime(2026, 12, 30, 10, tzinfo=timezone.utc)
    event = SimpleNamespace(
        event_id=uuid4(), run_id=uuid4(), report_id=uuid4(),
        event_type="delivery_failed", status="failed", attempt_count=2,
        recipient_count=1, error_code="smtp_delivery", occurred_at=occurred, expires_at=occurred + timedelta(days=30),
    )
    session = HistorySession([event])
    result = list_analytics_report_delivery_audit(
        request(session), months=1, limit=25, user={"tenant_id": str(tenant_id)}
    )
    assert result["items"][0]["error_code"] == "smtp_delivery"
    assert "email" not in result["items"][0]
    query, params = session.calls[0]
    assert "analytics_report_delivery_audit_by_tenant_month" in query
    assert params[0] == tenant_id
    assert params[2] == 25


def test_audit_writer_stores_only_safe_error_category_not_raw_provider_text():
    session = HistorySession()
    tenant_id, run_id, report_id = uuid4(), uuid4(), uuid4()
    record_report_audit_event(
        session, tenant_id, datetime(2026, 12, 30, tzinfo=timezone.utc),
        "delivery_failed", run_id, report_id, "failed", 3, 1, "smtp_delivery",
    )
    query, params = session.calls[0]
    assert query.startswith("INSERT INTO analytics_report_delivery_audit")
    assert params[0] == tenant_id
    assert params[7] == "failed"
    assert params[10] == "smtp_delivery"
    assert report_delivery_error_code(smtplib.SMTPException("private-provider-response")) == "smtp_delivery"


class WorkerSession(HistorySession):
    def __init__(self, schedule, member):
        super().__init__()
        self.schedule = schedule
        self.member = member

    def execute(self, query, params=None):
        self.calls.append((query, params))
        if query.startswith("SELECT name,report_type"):
            return Rows(one=self.schedule)
        if query.startswith("SELECT email,status"):
            return Rows(one=self.member)
        return Rows()


def worker_fixture():
    tenant_id, report_id, member_id = uuid4(), uuid4(), uuid4()
    scheduled_for = datetime(2026, 12, 30, 9, tzinfo=timezone.utc)
    schedule = SimpleNamespace(
        name="Daily activity", report_type="overview", frequency="daily",
        timezone="UTC", local_time="09:00", weekday=0, month_day=1,
        recipients_json='["' + str(member_id) + '"]', enabled=True,
        next_run_at=scheduled_for,
    )
    member = SimpleNamespace(email="member@example.com", status="active")
    due = SimpleNamespace(
        tenant_id=tenant_id, report_id=report_id, scheduled_for=scheduled_for,
        next_run_at=scheduled_for, shard=tenant_id.int % worker.REPORT_SHARDS,
        attempts=0,
    )
    return tenant_id, report_id, scheduled_for, schedule, member, due


def test_worker_records_started_and_successful_delivery(monkeypatch):
    tenant_id, report_id, scheduled_for, schedule, member, due = worker_fixture()
    session = WorkerSession(schedule, member)
    monkeypatch.setattr(worker, "generate_analytics_pdf", lambda *args: b"%PDF-test")
    sent = []
    monkeypatch.setattr(worker, "send_report_email", lambda *args: sent.append(args))
    result = worker.process_due_report(session, due, now=scheduled_for)
    assert result == "sent"
    assert len(sent) == 1
    run_insert = next(x for x in session.calls if x[0].startswith("INSERT INTO analytics_report_runs"))
    audit_inserts = [x for x in session.calls if x[0].startswith("INSERT INTO analytics_report_delivery_audit")]
    assert len(audit_inserts) == 2
    assert run_insert[1][0] == tenant_id
    assert run_insert[1][4] == report_id
    assert audit_inserts[0][1][6] == "run_started"
    assert audit_inserts[1][1][6] == "delivery_succeeded"
    finish = next(x for x in session.calls if x[0].startswith("UPDATE analytics_report_runs"))
    assert finish[1][0] == "sent"
    assert finish[1][2] == 1


def test_worker_records_failed_attempt_with_sanitized_error(monkeypatch):
    _, _, scheduled_for, schedule, member, due = worker_fixture()
    session = WorkerSession(schedule, member)
    monkeypatch.setattr(worker, "generate_analytics_pdf", lambda *args: b"%PDF-test")

    def fail_send(*args):
        raise smtplib.SMTPException("provider response contains private data")

    monkeypatch.setattr(worker, "send_report_email", fail_send)
    with pytest.raises(smtplib.SMTPException):
        worker.process_due_report(session, due, now=scheduled_for)
    finish = next(x for x in session.calls if x[0].startswith("UPDATE analytics_report_runs"))
    audit = [x for x in session.calls if x[0].startswith("INSERT INTO analytics_report_delivery_audit")]
    assert finish[1][0] == "failed"
    assert finish[1][3] == "smtp_delivery"
    assert len(audit) == 2
    assert audit[-1][1][6] == "delivery_failed"
    assert "provider response contains private data" not in repr(session.calls)

def test_owner_can_retry_failed_report_for_original_period():
    tenant_id, report_id, run_id = uuid4(), uuid4(), uuid4()
    started = datetime(2026, 12, 29, 9, tzinfo=timezone.utc)
    scheduled_for = datetime(2026, 12, 29, 8, tzinfo=timezone.utc)

    class RetrySession(HistorySession):
        def execute(self, query, params=None):
            self.calls.append((query, params))
            if "FROM analytics_report_runs_by_tenant_month" in query:
                return Rows([SimpleNamespace(
                    run_id=run_id, report_id=report_id, scheduled_for=scheduled_for, status="failed"
                )])
            if "FROM analytics_report_schedules_by_tenant" in query:
                return Rows(one=SimpleNamespace(enabled=False))
            return Rows()

    session = RetrySession()
    result = retry_analytics_report_run(
        str(run_id), request(session), date(2026, 12, 1),
        user={"tenant_id": str(tenant_id), "user_id": str(uuid4()), "role": "owner"},
    )
    assert result["queued"] is True
    assert result["trigger_type"] == "retry"
    due_insert = next(
        params for query, params in session.calls
        if query.startswith("INSERT INTO analytics_report_schedule_due_by_shard")
    )
    assert due_insert[2] == report_id
    assert due_insert[3] == tenant_id
    assert due_insert[4] == scheduled_for
    assert due_insert[6] == "retry"
    audit = next(
        params for query, params in session.calls
        if query.startswith("INSERT INTO analytics_report_delivery_audit")
    )
    assert audit[6] == "retry_queued"


def test_retry_rejects_non_failed_report_run():
    tenant_id, run_id = uuid4(), uuid4()

    class SentSession(HistorySession):
        def execute(self, query, params=None):
            self.calls.append((query, params))
            if "FROM analytics_report_runs_by_tenant_month" in query:
                return Rows([SimpleNamespace(
                    run_id=run_id, report_id=uuid4(), scheduled_for=datetime.now(timezone.utc), status="sent"
                )])
            return Rows()

    with pytest.raises(HTTPException) as caught:
        retry_analytics_report_run(
            str(run_id), request(SentSession()), date(2026, 12, 1),
            user={"tenant_id": str(tenant_id), "user_id": str(uuid4()), "role": "owner"},
        )
    assert caught.value.status_code == 409


def test_retry_requires_first_day_of_month():
    with pytest.raises(HTTPException) as caught:
        retry_analytics_report_run(
            str(uuid4()), request(HistorySession()), date(2026, 12, 2),
            user={"tenant_id": str(uuid4()), "user_id": str(uuid4()), "role": "owner"},
        )
    assert caught.value.status_code == 422



def test_report_run_history_supports_exact_status_and_trigger_filters():
    tenant_id = uuid4()
    started = datetime(2026, 12, 30, 10, tzinfo=timezone.utc)
    failed = SimpleNamespace(
        run_id=uuid4(), report_id=uuid4(), report_name="Failed report",
        report_type="overview", trigger_type="retry", scheduled_for=started,
        period_start=date(2026, 12, 1), period_end=date(2026, 12, 30),
        status="failed", attempt_count=2, recipient_count=1, error_code="smtp_delivery",
        started_at=started, completed_at=started,
    )
    sent = SimpleNamespace(**{**failed.__dict__, "run_id": uuid4(), "status": "sent", "trigger_type": "scheduled"})
    result = list_analytics_report_runs(
        request(HistorySession([failed, sent])), months=1, limit=20,
        status="failed", trigger_type="retry",
        user={"tenant_id": str(tenant_id)},
    )
    assert [item["run_id"] for item in result["items"]] == [str(failed.run_id)]
    assert result["filters"]["status"] == "failed"
    assert result["filters"]["trigger_type"] == "retry"


def test_report_run_history_rejects_invalid_report_id_filter():
    with pytest.raises(HTTPException) as caught:
        list_analytics_report_runs(
            request(HistorySession()), months=1, limit=20,
            report_id="not-a-uuid", user={"tenant_id": str(uuid4())},
        )
    assert caught.value.status_code == 422


def test_report_run_csv_export_uses_filtered_tenant_scoped_history():
    from app.analytics import export_analytics_report_runs_csv
    tenant_id = uuid4()
    started = datetime(2026, 12, 30, 10, tzinfo=timezone.utc)
    run = SimpleNamespace(
        run_id=uuid4(), report_id=uuid4(), report_name="Weekly, summary",
        report_type="overview", trigger_type="manual", scheduled_for=started,
        period_start=date(2026, 12, 1), period_end=date(2026, 12, 30),
        status="sent", attempt_count=1, recipient_count=2, error_code=None,
        started_at=started, completed_at=started,
    )
    response = export_analytics_report_runs_csv(
        request(HistorySession([run])), months=1, status="sent",
        trigger_type="manual", report_id=None,
        user={"tenant_id": str(tenant_id), "user_id": str(uuid4()), "role": "owner"},
    )
    assert response.media_type == "text/csv; charset=utf-8"
    assert 'filename="vytron-report-execution-history.csv"' in response.headers["content-disposition"]
