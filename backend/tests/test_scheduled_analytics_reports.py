from datetime import date, datetime, timezone
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.analytics import (
    _next_report_run,
    _report_period,
    create_analytics_report_schedule,
    export_analytics_pdf,
    generate_analytics_pdf,
)


class Result:
    def __init__(self, row=None):
        self.row = row

    def one(self):
        return self.row

    def __iter__(self):
        return iter([])


class Session:
    def __init__(self):
        self.calls = []

    def execute(self, query, params=None):
        self.calls.append((query, params))
        if query.startswith("SELECT user_id FROM users_by_tenant"):
            return Result(SimpleNamespace(user_id=params[1]))
        if "COUNT(*) AS total" in query:
            return Result(SimpleNamespace(total=4))
        return Result()


def req(session):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))


def test_pdf_export_returns_pdf_and_enforces_bounded_range():
    session = Session()
    response = export_analytics_pdf(
        "overview", req(session), "2026-12-01", "2026-12-01",
        {"tenant_id": str(uuid4()), "user_id": str(uuid4())},
    )
    assert response.media_type == "application/pdf"
    assert "vytron-overview" in response.headers["content-disposition"]
    pdf = generate_analytics_pdf(session, uuid4(), "overview", date(2026, 12, 1), date(2026, 12, 1))
    assert pdf.startswith(b"%PDF-")

    with pytest.raises(HTTPException) as caught:
        export_analytics_pdf(
            "overview", req(Session()), "2025-01-01", "2026-12-31",
            {"tenant_id": str(uuid4())},
        )
    assert caught.value.status_code == 422


def test_pdf_rejects_unknown_report_type():
    with pytest.raises(HTTPException) as caught:
        export_analytics_pdf(
            "not_a_report", req(Session()), "2026-12-01", "2026-12-02",
            {"tenant_id": str(uuid4())},
        )
    assert caught.value.status_code == 404


def test_alert_sla_schedule_persists_selected_management_sections():
    tenant_id, owner_id, member_id = uuid4(), uuid4(), uuid4()
    session = Session()
    result = create_analytics_report_schedule(
        req(session),
        {
            "name": "Monthly alert management",
            "report_type": "alert_sla",
            "report_config": {"sections": ["summary", "acknowledgement_sla", "audit_log"]},
            "frequency": "monthly",
            "timezone": "Asia/Kolkata",
            "local_time": "08:00",
            "month_day": 5,
            "recipients": [str(member_id)],
        },
        {"tenant_id": str(tenant_id), "user_id": str(owner_id), "role": "owner"},
    )
    assert result["report_id"]
    insert = next(params for query, params in session.calls if query.startswith("INSERT INTO analytics_report_schedules"))
    assert insert[3] == "alert_sla"
    assert json.loads(insert[-1]) == {
        "sections": ["summary", "acknowledgement_sla", "audit_log"]
    }


def test_schedule_create_is_tenant_scoped_and_persists_due_index():
    tenant_id, owner_id, member_id = uuid4(), uuid4(), uuid4()
    session = Session()
    result = create_analytics_report_schedule(
        req(session),
        {
            "name": "Weekly report",
            "report_type": "overview",
            "frequency": "weekly",
            "timezone": "Asia/Kolkata",
            "local_time": "09:30",
            "weekday": 1,
            "recipients": [str(member_id)],
        },
        {"tenant_id": str(tenant_id), "user_id": str(owner_id), "role": "owner"},
    )
    assert result["enabled"] is True
    assert result["next_run_at"]
    inserts = [query for query, _ in session.calls if query.startswith("INSERT INTO")]
    assert len(inserts) == 2
    assert "analytics_report_schedules_by_tenant" in inserts[0]
    assert "analytics_report_schedule_due_by_shard" in inserts[1]
    assert session.calls[0][1][0] == tenant_id


@pytest.mark.parametrize(
    "frequency,timezone_name,local_time,weekday,month_day",
    [
        ("daily", "UTC", "09:00", 0, 1),
        ("weekly", "UTC", "09:00", 2, 1),
        ("monthly", "UTC", "09:00", 0, 15),
    ],
)
def test_next_report_run_is_future_and_period_is_previous_period(
    frequency, timezone_name, local_time, weekday, month_day
):
    now = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)
    next_run = _next_report_run(
        now, frequency, timezone_name, local_time, weekday, month_day
    )
    assert next_run > now
    start, end = _report_period(next_run, frequency, timezone_name)
    assert start <= end
    if frequency == "daily":
        assert (end - start).days == 0
    elif frequency == "weekly":
        assert (end - start).days == 6
    else:
        assert start.day == 1
        assert end.day in range(28, 32)


def test_schedule_recipient_email_must_resolve_inside_same_tenant():
    tenant_id, owner_id, member_id = uuid4(), uuid4(), uuid4()

    class EmailSession(Session):
        def execute(self, query, params=None):
            self.calls.append((query, params))
            if "FROM users_by_email" in query:
                return Result(SimpleNamespace(tenant_id=tenant_id, user_id=member_id))
            return Result()

    session = EmailSession()
    created = create_analytics_report_schedule(
        req(session),
        {
            "name": "Monthly lifecycle",
            "report_type": "customer_lifecycle",
            "frequency": "monthly",
            "timezone": "UTC",
            "local_time": "08:00",
            "month_day": 5,
            "recipient_emails": ["member@example.com"],
        },
        {"tenant_id": str(tenant_id), "user_id": str(owner_id), "role": "owner"},
    )
    assert created["report_id"]
    insert = next(params for query, params in session.calls if query.startswith("INSERT INTO analytics_report_schedules"))
    assert str(member_id) in insert[9]


def test_monthly_report_period_is_the_immediately_previous_calendar_month():
    due = datetime(2027, 1, 15, 9, tzinfo=timezone.utc)
    assert _report_period(due, "monthly", "UTC") == (date(2026, 12, 1), date(2026, 12, 31))
