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
    session=Session([SimpleNamespace(status="draft",channel="email",scheduled_at=None),SimpleNamespace(approval_status="approved",approved_by=uuid4())])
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


def _launch_session(campaign,contacts):
    class LaunchSession:
        def __init__(self):
            self.calls=[]
        def execute(self,query,params):
            self.calls.append((str(query),params))
            if "FROM campaigns_by_tenant" in str(query) and "SELECT" in str(query):
                return Result(campaign)
            if "FROM campaign_approval_by_campaign" in str(query):
                return Result(SimpleNamespace(approval_status="approved",approved_by=uuid4()))
            if "FROM campaign_send_windows_by_tenant" in str(query):
                return Result(SimpleNamespace(enabled=False,timezone="Asia/Kolkata",start_time="09:00",end_time="17:00",weekdays_json="[1,2,3,4,5]"))
            if "FROM contacts_by_tenant" in str(query):
                return Result(contacts.get(params[1]))
            if "UPDATE campaigns_by_tenant" in str(query):
                return Result(SimpleNamespace(applied=True))
            raise AssertionError("Unexpected launch query: "+str(query))
    return LaunchSession()


def test_launch_queues_only_approved_consented_resend_email(monkeypatch):
    from app import campaigns
    from app.campaign_dispatch import DispatchReservation, DispatchEligibility
    tid,cid,contact_id,template_id=uuid4(),uuid4(),uuid4(),uuid4()
    campaign=SimpleNamespace(
        name="Launch",channel="email",status="draft",scheduled_at=None,
        audience_json=json.dumps({"contact_ids":[str(contact_id),str(contact_id)]}),
        content_json=json.dumps({"template_id":str(template_id),"subject":"Hello","body":"Welcome"}),
    )
    contact=SimpleNamespace(contact_id=contact_id,full_name="A",email="a@example.test",phone=None)
    session=_launch_session(campaign,{contact_id:contact})
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))
    queued=[]
    monkeypatch.setattr(campaigns,"load_tenant_provider_config",
                        lambda *args:{"provider":"resend","enabled":True,"credential_ref":f"env://{tid}/RESEND"})
    monkeypatch.setattr(campaigns,"create_tenant_resend_email_adapter",
                        lambda *args:SimpleNamespace(supports_idempotency=True,webhook_secret="whsec_test"))
    monkeypatch.setattr(campaigns,"check_approved_template",
                        lambda *args:DispatchEligibility(True,template_id=template_id,subject="Hello",body="Welcome"))
    monkeypatch.setattr(campaigns,"check_recipient_consent",
                        lambda *args:DispatchEligibility(True))
    monkeypatch.setattr(campaigns,"reserve_dispatch",
                        lambda *args,**kwargs:queued.append((args,kwargs)) or DispatchReservation(uuid4(),uuid4(),"key",True))
    monkeypatch.setattr(campaigns,"record_analytics_event",lambda *args:None)
    result=campaigns.launch_campaign(
        str(cid),request,{"tenant_id":str(tid),"user_id":str(uuid4())}
    )
    assert result["status"]=="sending"
    assert result["provider"]=="resend"
    assert result["audience_count"]==1
    assert result["queued_count"]==1
    assert len(queued)==1
    assert queued[0][0][1:5]==(tid,cid,contact_id,"email")
    assert any("UPDATE campaigns_by_tenant" in query for query,_ in session.calls)


def test_launch_blocks_whatsapp_until_provider_idempotency_adapter_exists(monkeypatch):
    from app import campaigns
    tid,cid=uuid4(),uuid4()
    campaign=SimpleNamespace(
        channel="whatsapp",status="draft",scheduled_at=None,
        audience_json="{}",content_json="{}",
    )
    session=_launch_session(campaign,{})
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))
    with pytest.raises(HTTPException) as exc:
        campaigns.launch_campaign(str(cid),request,{"tenant_id":str(tid)})
    assert exc.value.status_code==503
    assert "WhatsApp, Telegram and SMS remain blocked" in exc.value.detail
    assert not any("UPDATE campaigns_by_tenant" in query for query,_ in session.calls)


def test_launch_rejects_resend_without_verified_webhook_secret(monkeypatch):
    from app import campaigns
    from app.campaign_dispatch import DispatchEligibility
    tid,cid,contact_id,template_id=uuid4(),uuid4(),uuid4(),uuid4()
    campaign=SimpleNamespace(
        channel="email",status="draft",scheduled_at=None,
        audience_json=json.dumps({"contact_ids":[str(contact_id)]}),
        content_json=json.dumps({"template_id":str(template_id),"subject":"Hello","body":"Welcome"}),
    )
    contact=SimpleNamespace(contact_id=contact_id,email="a@example.test")
    session=_launch_session(campaign,{contact_id:contact})
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))
    monkeypatch.setattr(campaigns,"load_tenant_provider_config",
                        lambda *args:{"provider":"resend","enabled":True,"credential_ref":f"env://{tid}/RESEND"})
    monkeypatch.setattr(campaigns,"create_tenant_resend_email_adapter",
                        lambda *args:SimpleNamespace(supports_idempotency=True,webhook_secret=""))
    monkeypatch.setattr(campaigns,"check_approved_template",
                        lambda *args:DispatchEligibility(True,template_id=template_id))
    with pytest.raises(HTTPException) as exc:
        campaigns.launch_campaign(str(cid),request,{"tenant_id":str(tid)})
    assert exc.value.status_code==503
    assert "webhook signing secret" in exc.value.detail
    assert not any("UPDATE campaigns_by_tenant" in query for query,_ in session.calls)


def test_launch_rejects_future_scheduled_campaign(monkeypatch):
    from app import campaigns
    tid,cid=uuid4(),uuid4()
    campaign=SimpleNamespace(
        channel="email",status="scheduled",scheduled_at=datetime.now(timezone.utc)+timedelta(hours=1),
        audience_json="{}",content_json="{}",
    )
    session=_launch_session(campaign,{})
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))
    with pytest.raises(HTTPException) as exc:
        campaigns.launch_campaign(str(cid),request,{"tenant_id":str(tid)})
    assert exc.value.status_code==409
    assert "future time" in exc.value.detail


def test_schedule_rejects_unsupported_channel_before_writing_due_index():
    tid,cid=uuid4(),uuid4()
    session=Session([SimpleNamespace(status="draft",channel="whatsapp",scheduled_at=None),SimpleNamespace(approval_status="approved",approved_by=uuid4())])
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))
    with pytest.raises(HTTPException) as exc:
        schedule_campaign(
            str(cid),SimpleNamespace(scheduled_at=datetime.now(timezone.utc)+timedelta(hours=1)),
            request,{"tenant_id":str(tid),"user_id":str(uuid4())},
        )
    assert exc.value.status_code==503
    assert not any("INSERT INTO campaign_schedule_due_by_shard" in q for q,_ in session.calls)


def test_launch_rejects_campaign_without_owner_approval_before_provider_checks():
    tid,cid=uuid4(),uuid4()
    campaign=SimpleNamespace(channel="email",status="draft",scheduled_at=None,audience_json="{}",content_json="{}")
    class ApprovalSession:
        def __init__(self): self.calls=[]
        def execute(self,query,params):
            self.calls.append((query,params))
            if "FROM campaigns_by_tenant" in query: return Result(campaign)
            if "FROM campaign_approval_by_campaign" in query: return Result(None)
            raise AssertionError("No provider or campaign writes before approval")
    session=ApprovalSession()
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))
    with pytest.raises(HTTPException) as exc:
        campaigns.launch_campaign(str(cid),request,{"tenant_id":str(tid),"user_id":str(uuid4())})
    assert exc.value.status_code==409
    assert "approval is required" in exc.value.detail.lower()
    assert not any("UPDATE campaigns_by_tenant" in query for query,_ in session.calls)


def test_submit_campaign_for_approval_creates_pending_request_and_audit():
    tid,cid,actor=uuid4(),uuid4(),uuid4()
    class ApprovalSession:
        def __init__(self): self.calls=[]
        def execute(self,query,params):
            self.calls.append((query,params))
            if "FROM campaigns_by_tenant" in query: return Result(SimpleNamespace(status="draft"))
            if "FROM campaign_approval_by_campaign" in query: return Result(None)
            if "INSERT INTO campaign_approval_by_campaign" in query: return Result(SimpleNamespace(applied=True))
            return Result(None)
    session=ApprovalSession()
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))
    result=campaigns.submit_campaign_for_approval(
        str(cid),campaigns.CampaignApprovalDecisionInput(note="Ready for review"),request,
        {"tenant_id":str(tid),"user_id":str(actor),"role":"agent"},
    )
    assert result["approval_status"]=="pending"
    insert=next(call for call in session.calls if "INSERT INTO campaign_approval_by_campaign" in call[0])
    assert insert[1][0:3]==(tid,cid,"pending")
    assert any("INSERT INTO campaign_approval_events_by_tenant" in q for q,_ in session.calls)


def test_approve_campaign_is_owner_admin_only_and_uses_compare_and_set():
    tid,cid,actor=uuid4(),uuid4(),uuid4()
    class ApprovalSession:
        def __init__(self): self.calls=[]
        def execute(self,query,params):
            self.calls.append((query,params))
            if "FROM campaign_approval_by_campaign" in query:
                return Result(SimpleNamespace(approval_status="pending"))
            if "UPDATE campaign_approval_by_campaign" in query:
                return Result(SimpleNamespace(applied=True))
            return Result(None)
    session=ApprovalSession()
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))
    with pytest.raises(HTTPException) as exc:
        campaigns.approve_campaign(
            str(cid),campaigns.CampaignApprovalDecisionInput(note="OK"),request,
            {"tenant_id":str(tid),"user_id":str(actor),"role":"agent"},
        )
    assert exc.value.status_code==403
    assert not any("UPDATE campaign_approval_by_campaign" in q for q,_ in session.calls)
    result=campaigns.approve_campaign(
        str(cid),campaigns.CampaignApprovalDecisionInput(note="OK"),request,
        {"tenant_id":str(tid),"user_id":str(actor),"role":"owner"},
    )
    assert result["approval_status"]=="approved"
    update=next(call for call in session.calls if "UPDATE campaign_approval_by_campaign" in call[0])
    assert "IF approval_status=%s" in update[0]
    assert update[1][-1]=="pending"


def test_reject_campaign_persists_rejection_note():
    tid,cid,actor=uuid4(),uuid4(),uuid4()
    class ApprovalSession:
        def execute(self,query,params):
            if "FROM campaign_approval_by_campaign" in query:
                return Result(SimpleNamespace(approval_status="pending"))
            if "UPDATE campaign_approval_by_campaign" in query:
                assert params[0]=="rejected"
                assert params[3]=="Please revise the audience"
                return Result(SimpleNamespace(applied=True))
            return Result(None)
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=ApprovalSession())))
    result=campaigns.reject_campaign(
        str(cid),campaigns.CampaignApprovalDecisionInput(note="Please revise the audience"),request,
        {"tenant_id":str(tid),"user_id":str(actor),"role":"admin"},
    )
    assert result["approval_status"]=="rejected"


from app.campaigns import _next_campaign_send_time, CampaignSendWindowInput, update_campaign_send_window


def test_campaign_send_window_leaves_time_unchanged_inside_allowed_local_window():
    tenant_id=uuid4()
    class Session:
        def execute(self,query,params):
            return Result(SimpleNamespace(
                enabled=True,timezone="America/New_York",start_time="09:00",
                end_time="17:00",weekdays_json="[0,1,2,3,4]",
            ))
    requested=datetime(2027,1,4,16,0,tzinfo=timezone.utc)  # Monday 11:00 EST
    result,config=_next_campaign_send_time(Session(),tenant_id,requested)
    assert result==requested
    assert config["enabled"] is True


def test_campaign_send_window_defers_before_opening_to_same_day_local_time():
    tenant_id=uuid4()
    class Session:
        def execute(self,query,params):
            return Result(SimpleNamespace(
                enabled=True,timezone="America/New_York",start_time="09:00",
                end_time="17:00",weekdays_json="[0,1,2,3,4]",
            ))
    requested=datetime(2027,1,4,12,0,tzinfo=timezone.utc)  # Monday 07:00 EST
    result,_=_next_campaign_send_time(Session(),tenant_id,requested)
    assert result==datetime(2027,1,4,14,0,tzinfo=timezone.utc)


def test_campaign_send_window_defers_after_close_to_next_selected_weekday():
    tenant_id=uuid4()
    class Session:
        def execute(self,query,params):
            return Result(SimpleNamespace(
                enabled=True,timezone="America/New_York",start_time="09:00",
                end_time="17:00",weekdays_json="[0,1,2,3,4]",
            ))
    requested=datetime(2027,1,4,23,30,tzinfo=timezone.utc)  # Monday 18:30 EST
    result,_=_next_campaign_send_time(Session(),tenant_id,requested)
    assert result==datetime(2027,1,5,14,0,tzinfo=timezone.utc)


def test_campaign_send_window_owner_setting_is_persisted_and_validated():
    tid,actor=uuid4(),uuid4()
    class SaveSession:
        def __init__(self): self.calls=[]
        def execute(self,query,params):
            self.calls.append((query,params))
            return None
    session=SaveSession()
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))
    result=update_campaign_send_window(
        CampaignSendWindowInput(enabled=True,timezone="Asia/Kolkata",start_time="10:00",end_time="18:00",weekdays=[0,1,2,3,4,5]),
        request,{"tenant_id":str(tid),"user_id":str(actor),"role":"owner"},
    )
    assert result["updated"] is True
    assert result["weekdays"]==[0,1,2,3,4,5]
    query,params=session.calls[0]
    assert "INSERT INTO campaign_send_windows_by_tenant" in query
    assert params[0:3]==(tid,True,"Asia/Kolkata")


def test_campaign_send_window_rejects_admin_write_when_time_range_is_invalid():
    tid,actor=uuid4(),uuid4()
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=SimpleNamespace(execute=lambda *a:pytest.fail("invalid config must not write")))))
    with pytest.raises(HTTPException) as exc:
        update_campaign_send_window(
            CampaignSendWindowInput(enabled=True,timezone="Asia/Kolkata",start_time="17:00",end_time="09:00",weekdays=[0]),
            request,{"tenant_id":str(tid),"user_id":str(actor),"role":"admin"},
        )
    assert exc.value.status_code==422
