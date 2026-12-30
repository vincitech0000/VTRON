from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

import app.analytics as analytics


class Result:
    def __init__(self, row=None, rows=None):
        self.row = row
        self.rows = rows or []

    def one(self):
        return self.row

    def __iter__(self):
        return iter(self.rows)


class ManagementSession:
    def __init__(self, schedule=None, rows=None, member=True):
        self.calls = []
        self.schedule = schedule
        self.rows = rows or []
        self.member = member

    def execute(self, query, params=None):
        self.calls.append((query, params))
        if query.startswith("SELECT next_run_at,enabled"):
            return Result(self.schedule)
        if query.startswith("SELECT next_run_at FROM analytics_report_schedules"):
            return Result(self.schedule)
        if query.startswith("SELECT user_id FROM users_by_tenant"):
            return Result(SimpleNamespace(user_id=params[1]) if self.member else None)
        if "FROM analytics_report_downloads_by_tenant_month" in query:
            return Result(rows=self.rows)
        return Result()


def request(session):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))


def owner_user(tenant_id, user_id=None):
    return {
        "tenant_id": str(tenant_id),
        "user_id": str(user_id or uuid4()),
        "role": "owner",
    }


def test_on_demand_report_generation_records_download_run_and_audit(monkeypatch):
    tenant_id, actor_id = uuid4(), uuid4()
    session = ManagementSession()
    monkeypatch.setattr(analytics, "generate_analytics_pdf", lambda *args: b"%PDF-on-demand")
    response = analytics.generate_analytics_report_on_demand(
        request(session),
        {"report_type": "overview", "start_date": "2026-12-01", "end_date": "2026-12-02"},
        owner_user(tenant_id, actor_id),
    )
    assert response.media_type == "application/pdf"
    assert "vytron-overview-2026-12-01-to-2026-12-02.pdf" in response.headers["content-disposition"]
    download = next(params for query, params in session.calls if query.startswith("INSERT INTO analytics_report_downloads"))
    run = next(params for query, params in session.calls if query.startswith("INSERT INTO analytics_report_runs"))
    audit = next(params for query, params in session.calls if query.startswith("INSERT INTO analytics_report_delivery_audit"))
    assert download[0] == tenant_id and download[4] == "overview" and download[9] == actor_id
    assert run[7] == "manual" and run[11] == "generated" and run[16] == actor_id
    assert audit[6] == "manual_download_generated"


@pytest.mark.parametrize(
    "report_type,start_date,end_date,status",
    [
        ("unknown", "2026-12-01", "2026-12-02", 404),
        ("overview", "2026-12-03", "2026-12-02", 422),
        ("overview", "2025-01-01", "2026-12-31", 422),
    ],
)
def test_on_demand_report_validation(report_type, start_date, end_date, status):
    with pytest.raises(HTTPException) as caught:
        analytics.generate_analytics_report_on_demand(
            request(ManagementSession()),
            {"report_type": report_type, "start_date": start_date, "end_date": end_date},
            owner_user(uuid4()),
        )
    assert caught.value.status_code == status


def test_report_download_history_is_tenant_scoped_and_bounded():
    tenant_id = uuid4()
    downloaded = datetime(2026, 12, 30, 11, tzinfo=timezone.utc)
    row = SimpleNamespace(
        download_id=uuid4(), report_type="overview", period_start=date(2026, 12, 1),
        period_end=date(2026, 12, 2), file_name="report.pdf", file_size_bytes=1234,
        actor_id=uuid4(), downloaded_at=downloaded, expires_at=downloaded + timedelta(days=30),
    )
    session = ManagementSession(rows=[row])
    result = analytics.list_analytics_report_downloads(
        request(session), months=1, limit=10, user=owner_user(tenant_id)
    )
    assert result["items"][0]["file_size_bytes"] == 1234
    assert result["items"][0]["report_type"] == "overview"
    assert result["items"][0]["file_format"] == "pdf"
    query, params = session.calls[0]
    assert "analytics_report_downloads_by_tenant_month" in query
    assert params[0] == tenant_id and params[2] == 10


def test_update_schedule_reindexes_next_run_and_preserves_paused_state():
    tenant_id, report_id, member_id = uuid4(), uuid4(), uuid4()
    old_run = datetime(2027, 1, 1, 9, tzinfo=timezone.utc)
    current = SimpleNamespace(next_run_at=old_run, enabled=True)
    session = ManagementSession(schedule=current)
    result = analytics.update_analytics_report_schedule(
        str(report_id), request(session),
        {
            "name": "New report name", "report_type": "campaign_delivery",
            "frequency": "daily", "timezone": "Asia/Kolkata",
            "local_time": "10:30", "recipients": [str(member_id)],
        },
        owner_user(tenant_id),
    )
    assert result["enabled"] is True and result["next_run_at"]
    deletes = [x for x in session.calls if x[0].startswith("DELETE FROM analytics_report_schedule_due")]
    updates = [x for x in session.calls if x[0].startswith("UPDATE analytics_report_schedules")]
    inserts = [x for x in session.calls if x[0].startswith("INSERT INTO analytics_report_schedule_due")]
    assert len(deletes) == 1 and deletes[0][1][1] == old_run
    assert len(updates) == 1 and updates[0][1][0] == "New report name"
    assert len(inserts) == 1


def test_update_schedule_does_not_create_due_row_when_schedule_is_paused():
    tenant_id, report_id, member_id = uuid4(), uuid4(), uuid4()
    current = SimpleNamespace(next_run_at=None, enabled=False)
    session = ManagementSession(schedule=current)
    result = analytics.update_analytics_report_schedule(
        str(report_id), request(session),
        {
            "name": "Paused report", "report_type": "overview",
            "frequency": "weekly", "timezone": "UTC",
            "local_time": "09:00", "weekday": 2,
            "recipients": [str(member_id)],
        },
        owner_user(tenant_id),
    )
    assert result["enabled"] is False and result["next_run_at"] is None
    assert not any(x[0].startswith("INSERT INTO analytics_report_schedule_due") for x in session.calls)


def test_delete_schedule_removes_schedule_and_current_due_index():
    tenant_id, report_id = uuid4(), uuid4()
    old_run = datetime(2027, 1, 1, 9, tzinfo=timezone.utc)
    session = ManagementSession(schedule=SimpleNamespace(next_run_at=old_run))
    result = analytics.delete_analytics_report_schedule(
        str(report_id), request(session), owner_user(tenant_id)
    )
    assert result == {"report_id": str(report_id), "deleted": True}
    statements = [x[0] for x in session.calls]
    assert any(x.startswith("DELETE FROM analytics_report_schedule_due") for x in statements)
    assert any(x.startswith("DELETE FROM analytics_report_schedules_by_tenant") for x in statements)


def test_schedule_edit_and_delete_return_not_found_for_other_tenant_or_missing_schedule():
    tenant_id, report_id = uuid4(), uuid4()
    session = ManagementSession(schedule=None)
    with pytest.raises(HTTPException) as update_error:
        analytics.update_analytics_report_schedule(
            str(report_id), request(session),
            {"name": "x"}, owner_user(tenant_id),
        )
    assert update_error.value.status_code == 404
    with pytest.raises(HTTPException) as delete_error:
        analytics.delete_analytics_report_schedule(
            str(report_id), request(session), owner_user(tenant_id)
        )
    assert delete_error.value.status_code == 404
