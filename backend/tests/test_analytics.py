from datetime import date
import json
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
