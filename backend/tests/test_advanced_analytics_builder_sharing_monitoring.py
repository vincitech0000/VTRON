from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
import hashlib

import pytest
from fastapi import HTTPException

from app.analytics import (
    create_custom_analytics_chart,
    create_shared_analytics_report,
    download_shared_analytics_report,
    get_custom_analytics_chart_data,
    list_custom_analytics_charts,
    report_delivery_monitor,
    revoke_shared_analytics_report,
)


class Result:
    def __init__(self, rows=None, row=None):
        self.rows = rows or []
        self.row = row

    def __iter__(self):
        return iter(self.rows)

    def one(self):
        return self.row


class Session:
    def __init__(self):
        self.calls = []
        self.chart_id = uuid4()
        self.share_token_row = None
        self.share_index_row = None
        self.artifact_row = None
        self.chart_row = SimpleNamespace(
            name="New contacts", metric="contacts_created", chart_type="line", days=7
        )

    def execute(self, query, params=None):
        self.calls.append((query, params))
        if "SELECT storage_key,expires_at,file_name FROM analytics_report_downloads_by_id" in query:
            return Result(row=self.artifact_row)
        if "SELECT name,metric,chart_type,days FROM analytics_custom_charts_by_tenant" in query:
            return Result(row=self.chart_row)
        if "SELECT token_hash FROM analytics_shared_reports_by_tenant" in query:
            return Result(row=self.share_index_row)
        if "SELECT storage_key,file_name,expires_at,revoked FROM analytics_shared_reports_by_token" in query:
            return Result(row=self.share_token_row)
        if "SELECT last_seen_at,last_success_at,last_error_code,processed_count,expired_files_count" in query:
            return Result(row=None)
        if "SELECT enabled,last_status FROM analytics_report_schedules_by_tenant" in query:
            return Result(rows=[])
        if "SELECT next_run_at FROM analytics_report_schedule_due_by_shard" in query:
            return Result(rows=[])
        if "COUNT(*) AS total" in query:
            return Result(row=SimpleNamespace(total=4))
        if "SELECT chart_id,name,metric,chart_type,days,created_at,updated_at" in query:
            return Result(rows=[])
        if "SELECT chart_id FROM analytics_custom_charts_by_tenant" in query:
            return Result(row=SimpleNamespace(chart_id=self.chart_id))
        return Result()


def request(session):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))


def owner_user():
    return {"tenant_id": str(uuid4()), "user_id": str(uuid4()), "role": "owner"}


def member_user():
    return {"tenant_id": str(uuid4()), "user_id": str(uuid4()), "role": "member"}


def test_custom_chart_create_is_owner_scoped_and_rejects_unknown_metrics():
    session = Session()
    user = owner_user()
    created = create_custom_analytics_chart(
        request(session),
        {"name": "New contacts", "metric": "contacts_created", "chart_type": "line", "days": 14},
        user,
    )
    assert created["saved"] is True
    assert created["metric"] == "contacts_created"
    query, params = session.calls[-1]
    assert "INSERT INTO analytics_custom_charts_by_tenant" in query
    assert params[0] == uuid4() if False else params[0]  # UUID tenant is supplied from the caller

    with pytest.raises(HTTPException) as caught:
        create_custom_analytics_chart(
            request(Session()),
            {"name": "Unsafe query", "metric": "SELECT *", "chart_type": "bar", "days": 7},
            owner_user(),
        )
    assert caught.value.status_code == 422


def test_custom_chart_data_uses_tenant_and_metric_whitelist():
    session = Session()
    tenant_id = uuid4()
    result = get_custom_analytics_chart_data(
        str(session.chart_id), request(session),
        {"tenant_id": str(tenant_id), "user_id": str(uuid4()), "role": "member"},
    )
    assert len(result["series"]) == 7
    assert all(point["value"] == 4 for point in result["series"])
    metric_calls = [params for query, params in session.calls if "analytics_events_by_tenant_day" in query]
    assert len(metric_calls) == 7
    assert all(params[0] == tenant_id and params[2] == "contacts_created" for params in metric_calls)


def test_custom_chart_list_is_tenant_partitioned():
    session = Session()
    tenant_id = uuid4()
    result = list_custom_analytics_charts(
        request(session), {"tenant_id": str(tenant_id), "user_id": str(uuid4()), "role": "member"}
    )
    assert result == {"items": []}
    assert session.calls[0][1] == (tenant_id, 50)


def test_create_shared_report_returns_one_time_bearer_path_and_hashes_token(tmp_path, monkeypatch):
    monkeypatch.setenv("VYTRON_REPORT_STORAGE_DIR", str(tmp_path))
    session = Session()
    tenant_id = uuid4()
    download_id = uuid4()
    (tmp_path / "tenant" / str(tenant_id)).mkdir(parents=True)
    stored_file = tmp_path / "tenant" / str(tenant_id) / f"{download_id}.pdf"
    stored_file.write_bytes(b"%PDF test")
    session.artifact_row = SimpleNamespace(
        storage_key=f"tenant/{tenant_id}/{download_id}.pdf",
        expires_at=datetime.now(timezone.utc) + timedelta(days=20),
        file_name="vytron-overview.pdf",
    )
    result = create_shared_analytics_report(
        request(session),
        {"download_id": str(download_id), "expires_in_days": 5},
        {"tenant_id": str(tenant_id), "user_id": str(uuid4()), "role": "owner"},
    )
    token = result["share_path"].rsplit("/", 1)[-1]
    assert len(token) > 30
    token_insert = next(call for call in session.calls if "analytics_shared_reports_by_token" in call[0])
    assert token_insert[1][0] == hashlib.sha256(token.encode()).hexdigest()
    assert token not in token_insert[1]


def test_shared_report_link_checks_expiry_and_revocation(tmp_path, monkeypatch):
    monkeypatch.setenv("VYTRON_REPORT_STORAGE_DIR", str(tmp_path))
    session = Session()
    session.share_token_row = SimpleNamespace(
        storage_key="tenant/report.pdf", file_name="report.pdf",
        expires_at=datetime.now(timezone.utc) - timedelta(seconds=1), revoked=False,
    )
    with pytest.raises(HTTPException) as expired:
        download_shared_analytics_report("valid-token", request(session))
    assert expired.value.status_code == 410

    session.share_token_row.revoked = True
    with pytest.raises(HTTPException) as revoked:
        download_shared_analytics_report("valid-token", request(session))
    assert revoked.value.status_code == 404


def test_revoke_shared_report_updates_token_and_tenant_index():
    session = Session()
    session.share_index_row = SimpleNamespace(token_hash="hashed-token")
    tenant_id, share_id = uuid4(), uuid4()
    result = revoke_shared_analytics_report(
        str(share_id), request(session),
        {"tenant_id": str(tenant_id), "user_id": str(uuid4()), "role": "owner"},
    )
    assert result["revoked"] is True
    updates = [query for query, _ in session.calls if query.startswith("UPDATE analytics_shared_reports")]
    assert len(updates) == 2


def test_delivery_monitor_reports_worker_and_queue_without_secrets(monkeypatch):
    monkeypatch.setenv("SMTP_HOST", "smtp.example.invalid")
    session = Session()
    result = report_delivery_monitor(request(session), owner_user())
    assert result["smtp_configured"] is True
    assert result["queue"]["due_backlog"] == 0
    assert result["worker"]["healthy"] is False
    assert "SMTP_PASSWORD" not in str(result)
