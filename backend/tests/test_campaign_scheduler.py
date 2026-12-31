from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

from app import campaign_scheduler


class Result:
    def __init__(self,row=None): self.row=row
    def one(self): return self.row


class FakeSession:
    def __init__(self,rows,campaign):
        self.rows=rows
        self.campaign=campaign
        self.calls=[]
    def execute(self,query,params):
        query=str(query)
        self.calls.append((query,params))
        if "FROM campaign_schedule_due_by_shard" in query:
            return self.rows.get(params[0],[])
        if "FROM campaigns_by_tenant" in query and "SELECT status,scheduled_at" in query:
            return Result(self.campaign)
        if "FROM campaigns_by_tenant" in query:
            return Result(SimpleNamespace(status=self.campaign.status))
        return Result()


def test_scheduler_launches_due_email_campaign_and_removes_schedule(monkeypatch):
    tenant,campaign_id=uuid4(),uuid4()
    now=datetime.now(timezone.utc)
    row=SimpleNamespace(shard=0,scheduled_at=now-timedelta(minutes=1),
                        campaign_id=campaign_id,tenant_id=tenant)
    session=FakeSession({row.shard:[row]},SimpleNamespace(status="scheduled",channel="email",scheduled_at=row.scheduled_at))
    launched=[]
    monkeypatch.setattr(campaign_scheduler,"SHARDS",1)
    monkeypatch.setattr(campaign_scheduler,"launch_campaign",
                        lambda *args:launched.append(args) or {"status":"sending"})
    result=campaign_scheduler.process_due_campaigns_once(session,now)
    assert result["launched"]==1
    assert result["deferred"]==0
    assert len(launched)==1
    assert any("DELETE FROM campaign_schedule_due_by_shard" in q for q,_ in session.calls)


def test_scheduler_retains_schedule_when_provider_not_ready(monkeypatch):
    tenant,campaign_id=uuid4(),uuid4()
    now=datetime.now(timezone.utc)
    row=SimpleNamespace(shard=0,scheduled_at=now-timedelta(minutes=1),
                        campaign_id=campaign_id,tenant_id=tenant)
    session=FakeSession({row.shard:[row]},SimpleNamespace(status="scheduled",scheduled_at=row.scheduled_at))
    monkeypatch.setattr(campaign_scheduler,"SHARDS",1)
    def unavailable(*args):
        from fastapi import HTTPException
        raise HTTPException(503,"provider unavailable")
    monkeypatch.setattr(campaign_scheduler,"launch_campaign",unavailable)
    result=campaign_scheduler.process_due_campaigns_once(session,now)
    assert result["launched"]==0
    assert result["deferred"]==1
    assert not any("DELETE FROM campaign_schedule_due_by_shard" in q for q,_ in session.calls)


def test_scheduler_removes_paused_campaign_schedule(monkeypatch):
    tenant,campaign_id=uuid4(),uuid4()
    now=datetime.now(timezone.utc)
    row=SimpleNamespace(shard=0,scheduled_at=now-timedelta(minutes=1),
                        campaign_id=campaign_id,tenant_id=tenant)
    session=FakeSession({row.shard:[row]},SimpleNamespace(status="paused",scheduled_at=row.scheduled_at))
    monkeypatch.setattr(campaign_scheduler,"SHARDS",1)
    monkeypatch.setattr(campaign_scheduler,"launch_campaign",
                        lambda *args: (_ for _ in ()).throw(AssertionError("paused item must not launch")))
    result=campaign_scheduler.process_due_campaigns_once(session,now)
    assert result["removed"]==1
    assert result["launched"]==0


def test_scheduler_removes_legacy_due_row_for_unsupported_channel(monkeypatch):
    tenant,campaign_id=uuid4(),uuid4()
    now=datetime.now(timezone.utc)
    row=SimpleNamespace(shard=0,scheduled_at=now-timedelta(minutes=1),
                        campaign_id=campaign_id,tenant_id=tenant)
    session=FakeSession({0:[row]},SimpleNamespace(
        status="scheduled",channel="whatsapp",scheduled_at=row.scheduled_at
    ))
    monkeypatch.setattr(campaign_scheduler,"SHARDS",1)
    monkeypatch.setattr(campaign_scheduler,"launch_campaign",
                        lambda *args: (_ for _ in ()).throw(AssertionError("unsupported channel must not launch")))
    result=campaign_scheduler.process_due_campaigns_once(session,now)
    assert result["removed"]==1
    assert result["launched"]==0
    assert any("DELETE FROM campaign_schedule_due_by_shard" in q for q,_ in session.calls)
