from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app import analytics_report_worker as worker


class Result:
    def __init__(self, row=None, rows=None):
        self.row = row
        self.rows = rows or []

    def one(self):
        return self.row

    def __iter__(self):
        return iter(self.rows)


def test_due_queue_processing_emits_delay_alert_before_processing(monkeypatch):
    now = datetime(2026, 12, 31, 12, tzinfo=timezone.utc)
    tenant_id = uuid4()
    due = SimpleNamespace(
        shard=tenant_id.int % worker.REPORT_SHARDS,
        next_run_at=now - timedelta(seconds=900),
        report_id=uuid4(),
        tenant_id=tenant_id,
        scheduled_for=now - timedelta(minutes=20),
        attempts=0,
        trigger_type="scheduled",
    )

    class QueueSession:
        def execute(self, query, params=None):
            if query.startswith("SELECT shard,next_run_at,report_id,tenant_id"):
                return Result(rows=[due] if params[0] == due.shard else [])
            return Result()

    alerts = []
    monkeypatch.setattr(worker, "alert_queue_delay", lambda *args, **kwargs: alerts.append((args, kwargs)))
    monkeypatch.setattr(worker, "process_due_report", lambda *args, **kwargs: "sent")

    processed = worker.poll_due_reports_once(QueueSession(), now=now)
    assert processed == 1
    assert len(alerts) == 1
    assert alerts[0][0][1] == tenant_id
    assert alerts[0][0][2] == 900


def test_report_delivery_failure_emits_alert_without_swallowing_original_error(monkeypatch):
    tenant_id, report_id, member_id = uuid4(), uuid4(), uuid4()
    now = datetime(2026, 12, 31, 12, tzinfo=timezone.utc)
    schedule = SimpleNamespace(
        name="Daily report", report_type="overview", frequency="daily",
        timezone="UTC", local_time="09:00", weekday=0, month_day=1,
        recipients_json='["' + str(member_id) + '"]', enabled=True,
        next_run_at=now, max_attempts=3, retry_delay_seconds=60,
        report_config_json='{"sections":["summary","escalation_performance"]}',
    )
    due = SimpleNamespace(
        tenant_id=tenant_id, report_id=report_id, scheduled_for=now,
        next_run_at=now, shard=tenant_id.int % worker.REPORT_SHARDS,
        attempts=0, trigger_type="scheduled",
    )

    class DeliverySession:
        def execute(self, query, params=None):
            if query.startswith("SELECT name,report_type"):
                return Result(row=schedule)
            if query.startswith("SELECT email,status"):
                return Result(row=SimpleNamespace(email="owner@example.com", status="active"))
            return Result()

    generated = []
    monkeypatch.setattr(worker, "generate_analytics_pdf", lambda *args: generated.append(args) or b"%PDF-test")
    monkeypatch.setattr(worker, "send_report_email", lambda *args: (_ for _ in ()).throw(RuntimeError("SMTP unavailable")))
    captured = []
    monkeypatch.setattr(worker, "alert_delivery_failure", lambda *args, **kwargs: captured.append((args, kwargs)))

    with pytest.raises(RuntimeError, match="SMTP unavailable"):
        worker.process_due_report(DeliverySession(), due, now=now)

    assert len(captured) == 1
    assert captured[0][0][1] == tenant_id
    assert captured[0][0][2] == report_id
    assert captured[0][0][4] == "Daily report"
    assert captured[0][0][5] == "delivery_error"
    assert generated[0][-1] == {"sections": ["summary", "escalation_performance"]}
