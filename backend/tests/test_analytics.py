from datetime import date
import json
import pytest
from types import SimpleNamespace
from uuid import uuid4

from app.analytics import METRICS, analytics_overview


class FakeSession:
    def __init__(self, dirty=False, rollup=None):
        self.calls=[]
        self.dirty=dirty
        self.rollup=rollup

    def execute(self,query,params):
        self.calls.append((query,params))
        if "FROM analytics_rollup_dirty_by_shard" in query:
            return SimpleNamespace(one=lambda: SimpleNamespace(dirty_token=uuid4()) if self.dirty else None)
        if "FROM analytics_daily_rollups_by_tenant_day" in query:
            return SimpleNamespace(one=lambda: SimpleNamespace(metrics_json=json.dumps(self.rollup)) if self.rollup else None)
        return SimpleNamespace(one=lambda:SimpleNamespace(total=2))


def test_analytics_is_tenant_scoped_and_returns_requested_days():
    tenant=uuid4()
    session=FakeSession(dirty=True)
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))
    result=analytics_overview(request,2,{"tenant_id":str(tenant)})
    assert len(result["series"])==2
    assert result["totals"]["contacts_created"]==4
    raw_queries=[params for query,params in session.calls if "FROM analytics_events_by_tenant_day" in query]
    assert all(params[0]==tenant for params in raw_queries)


def test_analytics_overview_reads_clean_daily_rollup_without_raw_count_queries():
    tenant=uuid4()
    metrics={name:index+10 for index,name in enumerate(METRICS)}
    session=FakeSession(dirty=False,rollup=metrics)
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))
    result=analytics_overview(request,1,{"tenant_id":str(tenant)})
    assert result["series"][0]["contacts_created"]==metrics["contacts_created"]
    assert result["totals"]["outbound_messages"]==metrics["outbound_messages"]
    assert not any("FROM analytics_events_by_tenant_day" in query for query,_ in session.calls)
    assert any("FROM analytics_daily_rollups_by_tenant_day" in query for query,_ in session.calls)


def test_dirty_day_bypasses_rollup_and_reads_authoritative_event_ledger():
    tenant=uuid4()
    session=FakeSession(dirty=True,rollup={name:999 for name in METRICS})
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))
    result=analytics_overview(request,1,{"tenant_id":str(tenant)})
    assert result["totals"]["contacts_created"]==2
    assert any("FROM analytics_events_by_tenant_day" in query for query,_ in session.calls)


from decimal import Decimal
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from app.analytics import analytics_agent_workload, analytics_revenue


class WorkloadSession:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def execute(self, query, params):
        self.calls.append((query, params))
        metric = params[2]
        return self.rows.get(metric, [])


def test_agent_workload_is_tenant_scoped_and_excludes_unattributed_events():
    tenant_id, agent_id = uuid4(), uuid4()
    session = WorkloadSession({
        "outbound_messages": [
            SimpleNamespace(actor_id=agent_id, event_type="message.outbound"),
            SimpleNamespace(actor_id=None, event_type="message.outbound"),
        ],
        "tasks_created": [SimpleNamespace(actor_id=agent_id, event_type="tasks.created")],
        "deals_created": [],
    })
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))
    result = analytics_agent_workload(
        request, days=1, user={"tenant_id": str(tenant_id)}
    )
    assert result["agents"] == [{
        "actor_id": str(agent_id),
        "outbound_messages": 1,
        "tasks_created": 1,
        "deals_created": 0,
        "total_actions": 2,
    }]
    assert result["unattributed_events"]["outbound_messages"] == 1
    assert all(params[0] == tenant_id for _, params in session.calls)


def test_revenue_snapshot_groups_currency_and_does_not_convert_or_sum_currencies():
    tenant_id = uuid4()
    class RevenueSession:
        def __init__(self): self.calls=[]
        def execute(self, query, params):
            self.calls.append((query,params))
            assert params[0] == tenant_id
            return [
                SimpleNamespace(value=Decimal("1250.50"),currency="INR",status="won",stage="Closed Won"),
                SimpleNamespace(value=Decimal("900"),currency="INR",status="open",stage="Proposal"),
                SimpleNamespace(value=Decimal("100"),currency="USD",status="lost",stage="Closed Lost"),
            ]
    session=RevenueSession()
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))
    result=analytics_revenue(request,10000,{"tenant_id":str(tenant_id)})
    inr=next(item for item in result["currency_groups"] if item["currency"]=="INR")
    usd=next(item for item in result["currency_groups"] if item["currency"]=="USD")
    assert inr["won_deal_value"]=="1250.50"
    assert inr["open_pipeline_value"]=="900.00"
    assert usd["lost_deal_value"]=="100.00"
    assert result["deal_count"]==3
    assert "not recognized accounting revenue" in result["note"]


def test_revenue_snapshot_rejects_too_many_deals():
    tenant_id=uuid4()
    session=SimpleNamespace(execute=lambda *args,**kwargs:[SimpleNamespace(value=1,currency="INR",status="open",stage="Proposal")]*2)
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as exc:
        analytics_revenue(request,1,{"tenant_id":str(tenant_id)})
    assert exc.value.status_code==413
