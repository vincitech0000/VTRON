import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4
import pytest
from fastapi import HTTPException
from app import campaigns
from app.campaigns import (
    schedule_campaign, preview_campaign, campaign_delivery_report,
    DeliveryReplayInput, request_campaign_delivery_replay,
)

class Result:
    def __init__(self, row=None): self.row=row
    def one(self): return self.row

class Session:
    def __init__(self, rows): self.rows=iter(rows); self.calls=[]
    def execute(self, query, params):
        self.calls.append((query,params))
        return Result(next(self.rows,None))

def test_schedule_requires_future_timezone_aware_time():
    tid,cid=uuid4(),uuid4()
    session=Session([SimpleNamespace(status="draft")])
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))
    result=schedule_campaign(str(cid),SimpleNamespace(scheduled_at=datetime.now(timezone.utc)+timedelta(hours=1)),request,{"tenant_id":str(tid),"user_id":str(uuid4())})
    assert result["status"]=="scheduled"
    assert any("UPDATE campaigns_by_tenant" in query and params[0]=="scheduled" for query,params in session.calls)

def test_schedule_rejects_naive_time():
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=Session([]))))
    with pytest.raises(HTTPException) as exc:
        schedule_campaign(str(uuid4()),SimpleNamespace(scheduled_at=datetime.now()),request,{"tenant_id":str(uuid4())})
    assert exc.value.status_code==422

def test_preview_is_tenant_scoped_and_never_dispatches():
    tid,cid,contact_id=uuid4(),uuid4(),uuid4()
    session=Session([
        SimpleNamespace(channel="email",audience_json=json.dumps({"contact_ids":[str(contact_id)]}),content_json="{}",status="draft"),
        SimpleNamespace(contact_id=contact_id,full_name="A",email="a@example.com",phone=None),
        SimpleNamespace(consent_status="granted"),
    ])
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))
    result=preview_campaign(str(cid),request,{"tenant_id":str(tid)})
    assert result["recipient_count"]==1
    assert result["ineligible_count"]==0
    assert result["dispatch_ready"] is False
    assert all(call[1][0]==tid for call in session.calls)


def test_campaign_report_is_tenant_scoped_and_aggregates_dispatch_statuses():
    tid, cid = uuid4(), uuid4()
    class ReportSession:
        def __init__(self): self.calls=[]
        def execute(self, query, params):
            self.calls.append((query, params))
            if "FROM campaigns_by_tenant" in query:
                return Result(SimpleNamespace(campaign_id=cid,name="Launch",channel="email",status="completed"))
            return [
                SimpleNamespace(status="delivered",attempt_count=1),
                SimpleNamespace(status="failed",attempt_count=3),
                SimpleNamespace(status="queued",attempt_count=0),
                SimpleNamespace(status="sending",attempt_count=1),
            ]
    session=ReportSession()
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))
    report=campaign_delivery_report(str(cid),request,{"tenant_id":str(tid)})
    assert report["total_recipients"] == 4
    assert report["pending"] == 2
    assert report["attempts"] == 5
    assert report["counts"]["delivered"] == 1
    assert report["counts"]["failed"] == 1
    assert report["delivered_rate"] == 0.25
    assert all(params[0] == tid for _,params in session.calls)


def test_campaign_report_returns_404_for_campaign_outside_tenant():
    session=Session([None])
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))
    with pytest.raises(HTTPException) as exc:
        campaign_delivery_report(str(uuid4()),request,{"tenant_id":str(uuid4())})
    assert exc.value.status_code == 404


def test_owner_can_queue_replay_only_for_tenant_owned_terminal_callback(monkeypatch):
    tid, cid, did, actor = uuid4(), uuid4(), uuid4(), uuid4()
    replay_id = uuid4()
    payload = {
        "event_type": "campaign.delivery.webhook.received",
        "tenant_id": str(tid),
        "provider": "resend",
        "provider_event_id": "svix-event-1",
        "provider_message_id": "message-1",
        "delivery_event_type": "email.delivered",
        "occurred_at": datetime.now(timezone.utc).isoformat(),
        "raw_payload": {},
    }

    class ReplaySession:
        def __init__(self):
            self.calls = []
        def execute(self, query, params):
            self.calls.append((query, params))
            if "FROM campaigns_by_tenant" in query:
                return Result(SimpleNamespace(campaign_id=cid))
            if "FROM campaign_dispatch_by_campaign" in query:
                return Result(SimpleNamespace(dispatch_id=did))
            if "FROM campaign_delivery_event_processing_by_dispatch" in query:
                return Result(SimpleNamespace(
                    provider="resend", processed=False, terminal=True,
                    payload_json=json.dumps(payload),
                ))
            if "FROM campaign_delivery_replay_history_by_dispatch" in query:
                return []
            raise AssertionError("unexpected query: " + query)

    session = ReplaySession()
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))
    queued = []
    monkeypatch.setattr(
        campaigns, "enqueue_delivery_event_replay",
        lambda *args: queued.append(args) or replay_id,
    )
    result = request_campaign_delivery_replay(
        str(cid),
        DeliveryReplayInput(dispatch_id=str(did), provider_event_id="svix-event-1", reason="review"),
        request,
        {"tenant_id": str(tid), "user_id": str(actor)},
    )
    assert result["status"] == "queued"
    assert result["replay_id"] == str(replay_id)
    assert result["provider_event_id"] == "svix-event-1"
    assert queued[0][:4] == (session, tid, cid, did)
    assert queued[0][4] == "svix-event-1"
    assert queued[0][5] == payload
    assert queued[0][6] == actor
    assert all(params[0] == tid for _, params in session.calls)


def test_delivery_replay_rejects_non_terminal_events():
    tid, cid, did = uuid4(), uuid4(), uuid4()
    class ReplaySession:
        def execute(self, query, params):
            if "FROM campaigns_by_tenant" in query:
                return Result(SimpleNamespace(campaign_id=cid))
            if "FROM campaign_dispatch_by_campaign" in query:
                return Result(SimpleNamespace(dispatch_id=did))
            if "FROM campaign_delivery_event_processing_by_dispatch" in query:
                return Result(SimpleNamespace(processed=False, terminal=False, payload_json="{}"))
            raise AssertionError("replay history should not be read for non-terminal event")
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=ReplaySession())))
    with pytest.raises(HTTPException) as exc:
        request_campaign_delivery_replay(
            str(cid),
            DeliveryReplayInput(dispatch_id=str(did), provider_event_id="event-1"),
            request,
            {"tenant_id": str(tid), "user_id": str(uuid4())},
        )
    assert exc.value.status_code == 409


def test_delivery_replay_cannot_access_campaign_outside_tenant():
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=Session([None]))))
    with pytest.raises(HTTPException) as exc:
        request_campaign_delivery_replay(
            str(uuid4()),
            DeliveryReplayInput(dispatch_id=str(uuid4()), provider_event_id="event-1"),
            request,
            {"tenant_id": str(uuid4()), "user_id": str(uuid4())},
        )
    assert exc.value.status_code == 404
