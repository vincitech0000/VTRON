from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from starlette.responses import FileResponse

import app.analytics as analytics
import app.analytics_report_worker as worker


class Result:
    def __init__(self, row=None, rows=None):
        self.row = row
        self.rows = rows or []

    def one(self):
        return self.row

    def __iter__(self):
        return iter(self.rows)


class Session:
    def __init__(self, row=None, rows=None):
        self.row = row
        self.rows = rows or []
        self.calls = []

    def execute(self, query, params=None):
        self.calls.append((query, params))
        if "FROM analytics_report_retention_by_tenant" in query and query.startswith("SELECT"):
            return Result(self.row)
        if "FROM analytics_report_downloads_by_id" in query and query.startswith("SELECT"):
            return Result(self.row)
        if query.startswith("SELECT next_run_at FROM analytics_report_schedules"):
            return Result(self.row)
        if "FROM analytics_report_expired_files_by_shard" in query and query.startswith("SELECT"):
            return Result(rows=self.rows)
        return Result()


def request(session):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))


def owner(tenant_id=None, user_id=None):
    return {
        "tenant_id": str(tenant_id or uuid4()),
        "user_id": str(user_id or uuid4()),
        "role": "owner",
    }


def test_dashboard_preferences_persist_widget_order_and_default_range():
    tenant_id, user_id = uuid4(), uuid4()
    session = Session()
    result = analytics.update_dashboard_preferences(
        request(session),
        {"widgets": ["customer_lifecycle", "workspace_activity"], "default_days": 30},
        owner(tenant_id, user_id),
    )
    assert result == {
        "widgets": ["customer_lifecycle", "workspace_activity"],
        "default_days": 30,
        "saved": True,
    }
    query, params = session.calls[0]
    assert "default_days" in query
    assert params[0] == tenant_id
    assert params[1] == '["customer_lifecycle", "workspace_activity"]'
    assert params[2] == 30
    assert params[3] == user_id


@pytest.mark.parametrize("value", [1, 5, 365, True, "30"])
def test_dashboard_default_range_rejects_unsupported_values(value):
    with pytest.raises(HTTPException) as caught:
        analytics.update_dashboard_preferences(
            request(Session()),
            {"widgets": ["workspace_activity"], "default_days": value},
            owner(),
        )
    assert caught.value.status_code == 422


def test_report_retention_setting_is_owner_configured_and_bounded():
    tenant_id, user_id = uuid4(), uuid4()
    session = Session()
    result = analytics.update_analytics_report_retention(
        request(session), {"retention_days": 45}, owner(tenant_id, user_id)
    )
    assert result == {"retention_days": 45, "saved": True}
    query, params = session.calls[0]
    assert "analytics_report_retention_by_tenant" in query
    assert params == (tenant_id, 45, user_id, params[3])

    with pytest.raises(HTTPException) as caught:
        analytics.update_analytics_report_retention(
            request(Session()), {"retention_days": 0}, owner()
        )
    assert caught.value.status_code == 422


def test_report_artifact_is_archived_and_metadata_has_expiry(monkeypatch, tmp_path):
    monkeypatch.setenv("VYTRON_REPORT_STORAGE_DIR", str(tmp_path))
    tenant_id, actor_id = uuid4(), uuid4()
    session = Session(row=SimpleNamespace(retention_days=12))
    download_id, created_at, expires_at = analytics._record_report_download(
        session, tenant_id, actor_id, "overview",
        date(2026, 12, 1), date(2026, 12, 2),
        "vytron-overview.csv", b"date,count\n2026-12-01,4\n",
    )
    assert expires_at - created_at == timedelta(days=12)
    monthly = next(params for query, params in session.calls if query.startswith("INSERT INTO analytics_report_downloads_by_tenant_month"))
    by_id = next(params for query, params in session.calls if query.startswith("INSERT INTO analytics_report_downloads_by_id"))
    due = next(params for query, params in session.calls if query.startswith("INSERT INTO analytics_report_expired_files_by_shard"))
    assert monthly[0] == tenant_id and monthly[3] == download_id
    assert monthly[10] == f"{tenant_id}/{download_id}.csv"
    assert by_id[0] == tenant_id and by_id[1] == download_id
    assert due[2] == tenant_id and due[3] == download_id
    assert (tmp_path / monthly[10]).read_bytes() == b"date,count\n2026-12-01,4\n"


def test_retained_report_download_is_tenant_scoped_and_returns_file(monkeypatch, tmp_path):
    monkeypatch.setenv("VYTRON_REPORT_STORAGE_DIR", str(tmp_path))
    tenant_id, download_id = uuid4(), uuid4()
    relative = f"{tenant_id}/{download_id}.pdf"
    target = tmp_path / relative
    target.parent.mkdir(parents=True)
    target.write_bytes(b"%PDF-retained")
    row = SimpleNamespace(
        storage_key=relative,
        expires_at=datetime.now(timezone.utc) + timedelta(days=3),
        file_name="saved-report.pdf",
    )
    session = Session(row=row)
    response = analytics.download_retained_report_file(
        str(download_id), request(session), {"tenant_id": str(tenant_id)}
    )
    assert isinstance(response, FileResponse)
    assert Path(response.path) == target
    assert session.calls[0][1] == (tenant_id, download_id)


def test_expired_report_is_rejected_even_before_worker_cleanup(monkeypatch, tmp_path):
    monkeypatch.setenv("VYTRON_REPORT_STORAGE_DIR", str(tmp_path))
    tenant_id, download_id = uuid4(), uuid4()
    row = SimpleNamespace(
        storage_key=f"{tenant_id}/{download_id}.pdf",
        expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
        file_name="expired.pdf",
    )
    with pytest.raises(HTTPException) as caught:
        analytics.download_retained_report_file(
            str(download_id), request(Session(row=row)),
            {"tenant_id": str(tenant_id)},
        )
    assert caught.value.status_code == 410


def test_expiry_worker_removes_file_and_archive_metadata(monkeypatch, tmp_path):
    monkeypatch.setenv("VYTRON_REPORT_STORAGE_DIR", str(tmp_path))
    tenant_id, download_id = uuid4(), uuid4()
    expired_at = datetime(2026, 12, 1, tzinfo=timezone.utc)
    downloaded_at = datetime(2026, 11, 1, tzinfo=timezone.utc)
    relative = f"{tenant_id}/{download_id}.pdf"
    target = tmp_path / relative
    target.parent.mkdir(parents=True)
    target.write_bytes(b"%PDF-expired")
    row = SimpleNamespace(
        shard=tenant_id.int % worker.REPORT_SHARDS, expires_at=expired_at,
        tenant_id=tenant_id, download_id=download_id,
        download_month=date(2026, 11, 1), downloaded_at=downloaded_at,
        storage_key=relative,
    )

    class ExpirySession(Session):
        def execute(self, query, params=None):
            self.calls.append((query, params))
            if "FROM analytics_report_expired_files_by_shard" in query and query.startswith("SELECT"):
                if params[0] == row.shard:
                    return Result(rows=[row])
                return Result()
            return Result()

    session = ExpirySession()
    removed = worker.purge_expired_report_files_once(
        session, now=datetime(2027, 1, 1, tzinfo=timezone.utc), limit=10
    )
    assert removed == 1
    assert not target.exists()
    deletes = [query for query, _ in session.calls if query.startswith("DELETE FROM")]
    assert any("analytics_report_downloads_by_tenant_month" in query for query in deletes)
    assert any("analytics_report_downloads_by_id" in query for query in deletes)
    assert any("analytics_report_expired_files_by_shard" in query for query in deletes)


def test_manual_run_now_queues_a_distinct_due_row_without_changing_schedule():
    tenant_id, report_id = uuid4(), uuid4()
    scheduled = datetime.now(timezone.utc) + timedelta(days=1)
    session = Session(row=SimpleNamespace(next_run_at=scheduled))
    result = analytics.run_analytics_report_schedule_now(
        str(report_id), request(session), owner(tenant_id)
    )
    assert result == {
        "report_id": str(report_id), "queued": True, "trigger_type": "manual"
    }
    query, params = session.calls[-1]
    assert "trigger_type" in query
    assert params[2] == report_id
    assert params[6] == "manual"
    assert params[4] < scheduled


def test_manual_worker_run_does_not_reschedule_regular_schedule(monkeypatch):
    tenant_id, report_id, member_id = uuid4(), uuid4(), uuid4()
    scheduled = datetime(2027, 1, 2, 9, tzinfo=timezone.utc)
    now = datetime(2027, 1, 1, 10, tzinfo=timezone.utc)
    schedule = SimpleNamespace(
        name="Paused monthly", report_type="overview", frequency="monthly",
        timezone="UTC", local_time="09:00", weekday=0, month_day=1,
        recipients_json='["' + str(member_id) + '"]', enabled=False,
        next_run_at=scheduled, max_attempts=4, retry_delay_seconds=90,
    )
    member = SimpleNamespace(email="member@example.com", status="active")
    due = SimpleNamespace(
        tenant_id=tenant_id, report_id=report_id, scheduled_for=now,
        next_run_at=now, shard=tenant_id.int % worker.REPORT_SHARDS,
        attempts=0, trigger_type="manual",
    )

    class ManualSession(Session):
        def execute(self, query, params=None):
            self.calls.append((query, params))
            if query.startswith("SELECT name,report_type"):
                return Result(schedule)
            if query.startswith("SELECT email,status"):
                return Result(member)
            return Result()

    session = ManualSession()
    monkeypatch.setattr(worker, "generate_analytics_pdf", lambda *args: b"%PDF-manual")
    sent = []
    monkeypatch.setattr(worker, "send_report_email", lambda *args: sent.append(args))
    assert worker.process_due_report(session, due, now=now) == "sent"
    assert len(sent) == 1
    run = next(params for query, params in session.calls if query.startswith("INSERT INTO analytics_report_runs"))
    assert run[7] == "manual"
    updates = [query for query, _ in session.calls if query.startswith("UPDATE analytics_report_schedules")]
    assert updates and "next_run_at" not in updates[0]
    assert not any(query.startswith("INSERT INTO analytics_report_schedule_due") for query, _ in session.calls)
