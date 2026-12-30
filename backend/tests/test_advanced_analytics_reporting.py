from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.analytics import (
    export_overview_csv,
    get_dashboard_preferences,
    update_dashboard_preferences,
)


class Rows:
    def __init__(self, row=None):
        self.row = row

    def one(self):
        return self.row


class Session:
    def __init__(self):
        self.calls = []

    def execute(self, query, params=None):
        self.calls.append((query, params))
        if "analytics_dashboard_preferences_by_tenant" in query and query.startswith("SELECT"):
            return Rows()
        if "COUNT(*) AS total" in query:
            return Rows(SimpleNamespace(total=3))
        return Rows()


def request(session):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))


def test_overview_csv_is_tenant_scoped_and_has_date_rows():
    tenant = uuid4()
    session = Session()
    response = export_overview_csv(
        request(session), "2026-12-01", "2026-12-02", {"tenant_id": str(tenant), "user_id": str(uuid4())}
    )
    assert response.media_type == "text/csv; charset=utf-8"
    assert "2026-12-01" in response.headers["content-disposition"]
    assert len(session.calls) == 22
    assert all(params[0] == tenant for query, params in session.calls if not query.startswith("INSERT INTO analytics_report_expired_files_by_shard"))


@pytest.mark.parametrize(
    "start,end",
    [("2026-12-02", "2026-12-01"), ("bad", "2026-12-01"), ("2025-01-01", "2026-12-31")],
)
def test_overview_csv_rejects_invalid_or_unbounded_ranges(start, end):
    with pytest.raises(HTTPException) as caught:
        export_overview_csv(request(Session()), start, end, {"tenant_id": str(uuid4())})
    assert caught.value.status_code == 422


def test_dashboard_preferences_default_and_owner_save_validation():
    tenant, user_id = uuid4(), uuid4()
    session = Session()
    defaults = get_dashboard_preferences(request(session), {"tenant_id": str(tenant)})
    assert defaults["widgets"] == ["workspace_activity", "campaign_delivery", "customer_lifecycle"]

    saved = update_dashboard_preferences(
        request(session),
        {"widgets": ["campaign_delivery", "customer_lifecycle"]},
        {"tenant_id": str(tenant), "user_id": str(user_id), "role": "owner"},
    )
    assert saved == {"widgets": ["campaign_delivery", "customer_lifecycle"], "default_days": 7, "saved": True}
    query, params = session.calls[-1]
    assert "INSERT INTO analytics_dashboard_preferences_by_tenant" in query
    assert params[0] == tenant
    assert params[2] == 7
    assert params[3] == user_id

    with pytest.raises(HTTPException) as caught:
        update_dashboard_preferences(
            request(session), {"widgets": ["unknown"]},
            {"tenant_id": str(tenant), "user_id": str(user_id), "role": "owner"},
        )
    assert caught.value.status_code == 422
