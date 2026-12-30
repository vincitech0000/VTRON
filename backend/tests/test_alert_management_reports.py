import asyncio
import csv
import io
import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app import analytics as reports


class Result:
    def __init__(self, row=None, rows=None):
        self.row = row
        self.rows = rows or []

    def one(self):
        return self.row

    def __iter__(self):
        return iter(self.rows)


class Session:
    def __init__(self, event_rows=None, audit_rows=None):
        self.calls = []
        self.event_rows = event_rows or []
        self.audit_rows = audit_rows or []

    def execute(self, query, params=None):
        self.calls.append((query, params))
        if query.startswith("SELECT event_id,rule_id,rule_name"):
            return Result(rows=self.event_rows)
        if query.startswith("SELECT audit_id,event_id,rule_id"):
            return Result(rows=self.audit_rows)
        if query.startswith("SELECT retention_days"):
            return Result(row=SimpleNamespace(retention_days=30))
        return Result()


def request(session):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))


def owner(tenant_id, actor_id=None):
    return {"tenant_id": str(tenant_id), "user_id": str(actor_id or uuid4()), "role": "owner"}


def event_row(tenant_id=None):
    created = datetime(2026, 12, 5, 12, tzinfo=timezone.utc)
    return SimpleNamespace(
        event_id=uuid4(), rule_id=uuid4(), rule_name="Queue delay",
        alert_type="queue_delay", severity="warning", title="Queue delay",
        occurred_at=created, status="resolved",
        acknowledged_at=created + timedelta(seconds=120),
        resolved_at=created + timedelta(seconds=900),
        escalation_at=created + timedelta(seconds=600),
        escalated_at=None, escalation_channels=None, delivery_channels="in_app",
        ack_sla_seconds=300, resolution_sla_seconds=1800,
    )


def collect_response(response):
    async def read():
        chunks = []
        async for part in response.body_iterator:
            chunks.append(part if isinstance(part, bytes) else part.encode("utf-8"))
        return b"".join(chunks)
    return asyncio.run(read()).decode("utf-8")


def test_alert_report_config_defaults_and_accepts_selected_sections():
    defaults = reports._validated_report_config("alert_sla")
    assert defaults["sections"] == reports.DEFAULT_ALERT_MANAGEMENT_REPORT_SECTIONS

    selected = reports._validated_report_config(
        "alert_sla", {"sections": ["summary", "acknowledgement_sla", "audit_log"]}
    )
    assert selected["sections"] == ["summary", "acknowledgement_sla", "audit_log"]


@pytest.mark.parametrize("config", [
    [],
    {"sections": []},
    {"sections": ["summary", "summary"]},
    {"sections": ["unknown"]},
    {"sections": "summary"},
])
def test_alert_report_config_rejects_invalid_sections(config):
    with pytest.raises(HTTPException) as error:
        reports._validated_report_config("alert_sla", config)
    assert error.value.status_code == 422


def test_non_alert_reports_reject_alert_report_configuration():
    with pytest.raises(HTTPException) as error:
        reports._validated_report_config("overview", {"sections": ["summary"]})
    assert error.value.status_code == 422


def test_alert_report_pdf_generates_selected_management_sections(monkeypatch):
    tenant_id = uuid4()
    created = datetime(2026, 12, 5, 12, tzinfo=timezone.utc)
    item = {
        "event_id": str(uuid4()), "rule_id": str(uuid4()), "rule_name": "Queue",
        "alert_type": "queue_delay", "severity": "warning", "title": "Queue delay",
        "status": "resolved", "_occurred_at": created,
        "acknowledged_at": created + timedelta(seconds=60),
        "resolved_at": created + timedelta(seconds=600),
        "escalation_at": created + timedelta(seconds=300), "escalated_at": None,
        "delivery_channels": "in_app", "escalation_channels": None,
        "ack_sla_seconds": 300, "resolution_sla_seconds": 1800,
    }
    monkeypatch.setattr(
        "app.analytics_alerts.load_alert_events_for_period",
        lambda *args: ([item], False),
    )
    audit = SimpleNamespace(
        event_id=uuid4(), rule_id=uuid4(), action="alert_created",
        actor_id=None, status="open", occurred_at=created,
    )
    session = Session(audit_rows=[audit])
    pdf = reports.generate_analytics_pdf(
        session, tenant_id, "alert_sla", date(2026, 12, 1), date(2026, 12, 7),
        {"sections": ["summary", "acknowledgement_sla", "resolution_sla",
                      "escalation_performance", "daily_trend", "recent_events", "audit_log"]},
    )
    assert pdf.startswith(b"%PDF-")
    audit_queries = [(query, params) for query, params in session.calls if "analytics_alert_audit_by_tenant_month" in query]
    assert audit_queries
    assert all(params[0] == tenant_id for _, params in audit_queries)


def test_alert_event_csv_exports_sla_and_escalation_fields_tenant_scoped(monkeypatch):
    tenant_id, actor_id = uuid4(), uuid4()
    row = event_row()
    session = Session(event_rows=[row])
    monkeypatch.setattr(reports, "_write_report_artifact", lambda *args: "tenant/report.csv")
    response = reports.export_alerts_csv(
        request(session), "2026-12-01", "2026-12-31",
        fields="event_id,status,acknowledgement_seconds,ack_sla_result,resolution_seconds,resolution_sla_result,escalation_status",
        user=owner(tenant_id, actor_id),
    )
    content = collect_response(response)
    records = list(csv.DictReader(io.StringIO(content)))
    assert response.media_type == "text/csv; charset=utf-8"
    assert len(records) == 1
    assert records[0]["status"] == "resolved"
    assert records[0]["acknowledgement_seconds"] == "120"
    assert records[0]["ack_sla_result"] == "met"
    assert records[0]["resolution_seconds"] == "900"
    assert records[0]["resolution_sla_result"] == "met"
    assert records[0]["escalation_status"] == "cancelled"
    event_query = next((params for query, params in session.calls if query.startswith("SELECT event_id,rule_id,rule_name")), None)
    assert event_query == (tenant_id, date(2026, 12, 1), 200)
    download = next(params for query, params in session.calls if query.startswith("INSERT INTO analytics_report_downloads_by_tenant_month"))
    assert download[0] == tenant_id and download[4] == "alert_sla"


def test_alert_csv_rejects_unknown_or_duplicate_fields():
    with pytest.raises(HTTPException) as unknown:
        reports.export_alerts_csv(
            request(Session()), "2026-12-01", "2026-12-02", "event_id,body",
            user=owner(uuid4()),
        )
    assert unknown.value.status_code == 422

    with pytest.raises(HTTPException) as duplicate:
        reports.export_alerts_csv(
            request(Session()), "2026-12-01", "2026-12-02", "event_id,event_id",
            user=owner(uuid4()),
        )
    assert duplicate.value.status_code == 422


def test_alert_audit_csv_is_tenant_scoped_and_excludes_unconfigured_secrets(monkeypatch):
    tenant_id = uuid4()
    occurred = datetime(2026, 12, 5, 9, tzinfo=timezone.utc)
    row = SimpleNamespace(
        audit_id=uuid4(), event_id=uuid4(), rule_id=uuid4(), action="escalated",
        actor_id=None, status="open", occurred_at=occurred,
        details_json='{"delivery_channels":"in_app","dispatch_delay_seconds":15}',
    )
    session = Session(audit_rows=[row])
    monkeypatch.setattr(reports, "_write_report_artifact", lambda *args: "tenant/audit.csv")
    response = reports.export_alert_audit_csv(
        request(session), "2026-12-01", "2026-12-31", user=owner(tenant_id)
    )
    rows = list(csv.DictReader(io.StringIO(collect_response(response))))
    assert len(rows) == 1
    assert rows[0]["action"] == "escalated"
    assert "recipient" not in rows[0]["details"].lower()
    query = next(params for text, params in session.calls if text.startswith("SELECT audit_id,event_id,rule_id"))
    assert query == (tenant_id, date(2026, 12, 1), 200)


@pytest.mark.parametrize("days", [91, 366])
def test_alert_report_pdf_range_is_limited_to_90_days(days):
    start = date(2026, 1, 1)
    end = start + timedelta(days=days - 1)
    with pytest.raises(HTTPException) as error:
        reports._validate_pdf_report_request("alert_sla", start.isoformat(), end.isoformat())
    assert error.value.status_code == 422

def test_executive_alert_xlsx_has_summary_sla_events_and_escalations(monkeypatch):
    tenant_id, actor_id = uuid4(), uuid4()
    created = datetime(2026, 12, 5, 12, tzinfo=timezone.utc)
    event = {
        "event_id": str(uuid4()), "rule_id": str(uuid4()), "rule_name": "Queue delay",
        "alert_type": "queue_delay", "severity": "warning", "status": "resolved",
        "_occurred_at": created,
        "acknowledged_at": created + timedelta(seconds=120),
        "resolved_at": created + timedelta(seconds=900),
        "escalation_at": created + timedelta(seconds=300),
        "escalated_at": created + timedelta(seconds=330),
        "delivery_channels": "in_app", "escalation_channels": "in_app",
        "ack_sla_seconds": 300, "resolution_sla_seconds": 1800,
    }
    monkeypatch.setattr(
        "app.analytics_alerts.load_alert_events_for_period",
        lambda *args: ([event], False),
    )
    monkeypatch.setattr(reports, "_record_report_download", lambda *args: None)
    response = reports.export_alert_management_xlsx(
        request(Session()), "2026-12-01", "2026-12-31",
        user=owner(tenant_id, actor_id),
    )
    async def read_binary():
        chunks = []
        async for part in response.body_iterator:
            chunks.append(part if isinstance(part, bytes) else part.encode("utf-8"))
        return b"".join(chunks)
    content = asyncio.run(read_binary())
    assert response.media_type == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    from openpyxl import load_workbook
    workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    assert workbook.sheetnames == [
        "Executive summary", "SLA performance", "Alert events", "Escalations"
    ]
    assert workbook["Executive summary"]["A6"].value == "Metric"
    assert workbook["SLA performance"]["A2"].value == "Acknowledgement"
    assert workbook["SLA performance"]["B2"].value == 1
    assert workbook["Alert events"]["A2"].value == event["event_id"]
    assert workbook["Escalations"]["E2"].value == "sent"
    workbook.close()

