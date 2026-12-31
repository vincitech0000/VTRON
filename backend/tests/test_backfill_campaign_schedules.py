from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.backfill_campaign_schedules import backfill_tenant_schedules, parse_tenant_ids


class FakeSession:
    def __init__(self,rows):
        self.rows=rows
        self.calls=[]
    def execute(self,query,params):
        self.calls.append((str(query),params))
        if "FROM campaigns_by_tenant" in str(query):
            return iter(self.rows)
        return SimpleNamespace()


def test_parse_requires_explicit_unique_tenants():
    first,second=uuid4(),uuid4()
    assert parse_tenant_ids(f"{first},{second}") == [first,second]
    with pytest.raises(ValueError,match="global tenant scans"):
        parse_tenant_ids("")
    with pytest.raises(ValueError,match="duplicate"):
        parse_tenant_ids(f"{first},{first}")


def test_backfill_indexes_only_scheduled_rows_for_explicit_tenant():
    tenant,one,two,three=uuid4(),uuid4(),uuid4(),uuid4()
    now=datetime.now(timezone.utc)
    session=FakeSession([
        SimpleNamespace(campaign_id=one,status="scheduled",scheduled_at=now),
        SimpleNamespace(campaign_id=two,status="draft",scheduled_at=now),
        SimpleNamespace(campaign_id=three,status="scheduled",scheduled_at=None),
    ])
    result=backfill_tenant_schedules(session,tenant)
    assert result["campaigns_scanned"]==3
    assert result["scheduled_rows_indexed"]==1
    inserts=[(q,p) for q,p in session.calls if "INSERT INTO campaign_schedule_due_by_shard" in q]
    assert len(inserts)==1
    assert inserts[0][1] == (one.int%16,now,one,tenant)


def test_backfill_refuses_to_continue_past_explicit_safety_limit():
    tenant=uuid4()
    now=datetime.now(timezone.utc)
    rows=[
        SimpleNamespace(campaign_id=uuid4(),status="draft",scheduled_at=None)
        for _ in range(2)
    ]
    with pytest.raises(RuntimeError,match="safety limit"):
        backfill_tenant_schedules(FakeSession(rows),tenant,max_campaigns=1)
