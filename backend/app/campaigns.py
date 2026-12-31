import csv
import json
from datetime import datetime, time as time_of_day, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from io import StringIO
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from .auth import current_user, owner
from .telemetry import record_analytics_event
from .segments import resolve_segment
from .campaign_dispatch import (
    DispatchBlocked,
    check_approved_template,
    check_recipient_consent,
    enqueue_delivery_event_replay,
    reserve_dispatch,
)
from .campaign_provider_config import load_tenant_provider_config
from .campaign_email_resend import create_tenant_resend_email_adapter
from .campaign_secrets import EnvironmentCampaignSecretResolver

router = APIRouter()

MAX_CAMPAIGN_DISPATCHES = 5000
MAX_CAMPAIGN_CALLBACK_EVENTS = 10000
MAX_CAMPAIGN_REPLAY_HISTORY_ROWS = 10000
MAX_CAMPAIGN_DISPATCHES = 5000


def _tenant(user):
    return UUID(user["tenant_id"])


def _serialize(row):
    result = {}
    for key in row._fields:
        value = getattr(row, key)
        if isinstance(value, (UUID, datetime)):
            value = str(value)
        result[key] = value
    for key in ("audience_json", "content_json"):
        if result.get(key):
            try:
                result[key] = json.loads(result[key])
            except (TypeError, ValueError):
                pass
    return result


class CampaignCreate(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    channel: str = Field(pattern="^(whatsapp|telegram|email|sms)$")
    audience: dict = Field(default_factory=dict)
    content: dict = Field(default_factory=dict)


class CampaignSendWindowInput(BaseModel):
    enabled: bool = False
    timezone: str = Field(default="Asia/Kolkata", min_length=1, max_length=80)
    start_time: str = Field(default="09:00", pattern=r"^([01]\\d|2[0-3]):[0-5]\\d$")
    end_time: str = Field(default="17:00", pattern=r"^([01]\\d|2[0-3]):[0-5]\\d$")
    weekdays: list[int] = Field(default_factory=lambda: [1,2,3,4,5], min_length=1, max_length=7)


class CampaignApprovalDecisionInput(BaseModel):
    note: str | None = Field(default=None, max_length=500)


class ScheduleInput(BaseModel):
    scheduled_at: datetime


class DeliveryReplayInput(BaseModel):
    dispatch_id: str
    provider_event_id: str = Field(min_length=1, max_length=255)
    reason: str | None = Field(default=None, max_length=500)


@router.get("/campaigns")
def list_campaigns(request: Request, limit: int = Query(50, ge=1, le=200), user=Depends(current_user)):
    session=request.app.state.cassandra_session
    tenant_id=_tenant(user)
    rows=list(session.execute(
        "SELECT * FROM campaigns_by_tenant WHERE tenant_id=%s LIMIT %s",
        (tenant_id, limit),
    ))
    approvals=list(session.execute(
        "SELECT campaign_id,approval_status,requested_by,requested_at,approved_by,approved_at,decision_note "
        "FROM campaign_approval_by_campaign WHERE tenant_id=%s LIMIT %s",
        (tenant_id,limit),
    ))
    by_campaign={str(row.campaign_id):row for row in approvals}
    items=[]
    for row in rows:
        item=_serialize(row)
        approval=by_campaign.get(str(row.campaign_id))
        item["approval_status"]=getattr(approval,"approval_status","not_submitted") if approval else "not_submitted"
        item["approval_requested_by"]=str(approval.requested_by) if approval and getattr(approval,"requested_by",None) else None
        item["approval_requested_at"]=str(approval.requested_at) if approval and getattr(approval,"requested_at",None) else None
        item["approved_by"]=str(approval.approved_by) if approval and getattr(approval,"approved_by",None) else None
        item["approved_at"]=str(approval.approved_at) if approval and getattr(approval,"approved_at",None) else None
        item["approval_note"]=getattr(approval,"decision_note",None) if approval else None
        items.append(item)
    return {"items":items}


@router.post("/campaigns", status_code=201)
def create_campaign(body: CampaignCreate, request: Request, user=Depends(current_user)):
    campaign_id = uuid4()
    now = datetime.now(timezone.utc)
    session=request.app.state.cassandra_session
    tid=_tenant(user)
    session.execute(
        "INSERT INTO campaigns_by_tenant (tenant_id,campaign_id,name,channel,status,audience_json,content_json,created_at,updated_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (tid, campaign_id, body.name, body.channel, "draft", json.dumps(body.audience), json.dumps(body.content), now, now),
    )
    record_analytics_event(session,tid,"campaigns_created","campaign.created","campaign",campaign_id,now,UUID(user["user_id"]))
    return {"campaign_id": str(campaign_id), "status": "draft"}


@router.get("/campaigns/{campaign_id}")
def get_campaign(campaign_id: str, request: Request, user=Depends(current_user)):
    try:
        cid = UUID(campaign_id)
    except ValueError:
        raise HTTPException(400, "Invalid campaign id")
    row = request.app.state.cassandra_session.execute(
        "SELECT * FROM campaigns_by_tenant WHERE tenant_id=%s AND campaign_id=%s",
        (_tenant(user), cid),
    ).one()
    if not row:
        raise HTTPException(404, "Campaign not found")
    item=_serialize(row)
    approval=request.app.state.cassandra_session.execute(
        "SELECT approval_status,requested_by,requested_at,approved_by,approved_at,decision_note "
        "FROM campaign_approval_by_campaign WHERE tenant_id=%s AND campaign_id=%s",
        (_tenant(user),cid),
    ).one()
    item["approval_status"]=getattr(approval,"approval_status","not_submitted") if approval else "not_submitted"
    item["approval_requested_by"]=str(approval.requested_by) if approval and getattr(approval,"requested_by",None) else None
    item["approval_requested_at"]=str(approval.requested_at) if approval and getattr(approval,"requested_at",None) else None
    item["approved_by"]=str(approval.approved_by) if approval and getattr(approval,"approved_by",None) else None
    item["approved_at"]=str(approval.approved_at) if approval and getattr(approval,"approved_at",None) else None
    item["approval_note"]=getattr(approval,"decision_note",None) if approval else None
    return item


@router.post("/campaigns/{campaign_id}/preview")
def preview_campaign(campaign_id: str, request: Request, user=Depends(current_user)):
    try:
        cid = UUID(campaign_id)
    except ValueError:
        raise HTTPException(400, "Invalid campaign id")
    session, tid = request.app.state.cassandra_session, _tenant(user)
    row = session.execute(
        "SELECT channel,audience_json,content_json,status FROM campaigns_by_tenant WHERE tenant_id=%s AND campaign_id=%s",
        (tid, cid),
    ).one()
    if not row:
        raise HTTPException(404, "Campaign not found")
    audience = json.loads(row.audience_json or "{}")
    if audience.get("segment_id"):
        _, audience_contacts = resolve_segment(session, tid, audience["segment_id"])
        if len(audience_contacts) > 500:
            raise HTTPException(422, "Campaign preview supports up to 500 matched contacts; narrow the segment")
    else:
        contact_ids = audience.get("contact_ids", [])
        if not isinstance(contact_ids, list) or len(contact_ids) > 500:
            raise HTTPException(422, "Preview supports up to 500 explicit contact_ids")
        audience_contacts = []
        for value in contact_ids:
            try:
                contact_id = UUID(str(value))
            except (ValueError, TypeError):
                raise HTTPException(422, "Audience contains an invalid contact id")
            contact = session.execute(
                "SELECT contact_id,full_name,email,phone FROM contacts_by_tenant WHERE tenant_id=%s AND contact_id=%s",
                (tid, contact_id),
            ).one()
            if contact:
                audience_contacts.append(contact)
    valid = []
    ineligible = 0
    for contact in audience_contacts:
        consent = session.execute(
            "SELECT consent_status FROM contact_channel_consent_by_contact WHERE tenant_id=%s AND contact_id=%s AND channel=%s",
            (tid, contact.contact_id, row.channel),
        ).one()
        if not consent or consent.consent_status != "granted":
            ineligible += 1
            continue
        valid.append({"contact_id": str(contact.contact_id), "name": contact.full_name, "email": contact.email, "phone": contact.phone})
    return {
        "campaign_id": str(cid),
        "channel": row.channel,
        "recipient_count": len(valid),
        "ineligible_count": ineligible,
        "recipients": valid,
        "content": json.loads(row.content_json or "{}"),
        "dispatch_ready": False,
        "notice": "Preview only. Only contacts with explicit consent for this channel are included. No messages have been sent; provider dispatch and delivery webhooks are still required.",
    }




def _campaign_send_window(session, tenant_id):
    row=session.execute(
        "SELECT enabled,timezone,start_time,end_time,weekdays_json "
        "FROM campaign_send_windows_by_tenant WHERE tenant_id=%s",
        (tenant_id,),
    ).one()
    if not row:
        return {"enabled":False,"timezone":"Asia/Kolkata","start_time":"09:00","end_time":"17:00","weekdays":[1,2,3,4,5]}
    try:
        weekdays=json.loads(getattr(row,"weekdays_json","[1,2,3,4,5]") or "[1,2,3,4,5]")
        if not isinstance(weekdays,list) or not weekdays or any(type(day) is not int or day not in range(7) for day in weekdays):
            raise ValueError("invalid weekdays")
        config={
            "enabled":bool(getattr(row,"enabled",False)),
            "timezone":str(getattr(row,"timezone","Asia/Kolkata") or "Asia/Kolkata"),
            "start_time":str(getattr(row,"start_time","09:00") or "09:00"),
            "end_time":str(getattr(row,"end_time","17:00") or "17:00"),
            "weekdays":sorted(set(weekdays)),
        }
        zone=ZoneInfo(config["timezone"])
        start=time_of_day.fromisoformat(config["start_time"])
        end=time_of_day.fromisoformat(config["end_time"])
        if start>=end:
            raise ValueError("send window end must follow start")
        if not config["weekdays"]:
            raise ValueError("no send weekdays")
        config["_zone"]=zone
        config["_start"]=start
        config["_end"]=end
        return config
    except (ZoneInfoNotFoundError,ValueError,TypeError) as exc:
        raise HTTPException(503,"Campaign send-window configuration is invalid; ask a workspace owner to correct it") from exc


def _next_campaign_send_time(session, tenant_id, requested_at):
    config=_campaign_send_window(session,tenant_id)
    requested=requested_at.replace(tzinfo=timezone.utc) if requested_at.tzinfo is None else requested_at.astimezone(timezone.utc)
    if not config["enabled"]:
        return requested,config
    zone=config["_zone"]
    local=requested.astimezone(zone)
    for day_offset in range(0,15):
        target_date=local.date()+timedelta(days=day_offset)
        if target_date.weekday() not in config["weekdays"]:
            continue
        opening=datetime.combine(target_date,config["_start"],tzinfo=zone)
        closing=datetime.combine(target_date,config["_end"],tzinfo=zone)
        if day_offset==0 and opening<=local<closing:
            return requested,config
        if local<opening:
            return opening.astimezone(timezone.utc),config
    raise HTTPException(503,"No permitted campaign send window was found in the next 14 days")


@router.get("/campaign-send-window")
def get_campaign_send_window(request:Request,user=Depends(current_user)):
    if user.get("role") not in {"owner","admin"}:
        raise HTTPException(403,"Workspace owner or admin role required")
    config=_campaign_send_window(request.app.state.cassandra_session,_tenant(user))
    return {key:value for key,value in config.items() if not key.startswith("_")}


@router.put("/campaign-send-window")
def update_campaign_send_window(body:CampaignSendWindowInput,request:Request,user=Depends(current_user)):
    if user.get("role") not in {"owner","admin"}:
        raise HTTPException(403,"Workspace owner or admin role required")
    try:
        ZoneInfo(body.timezone)
        start=time_of_day.fromisoformat(body.start_time)
        end=time_of_day.fromisoformat(body.end_time)
    except (ZoneInfoNotFoundError,ValueError) as exc:
        raise HTTPException(422,"Use a valid IANA timezone and HH:MM send window times") from exc
    weekdays=sorted(set(body.weekdays))
    if any(type(day) is not int or day not in range(7) for day in weekdays):
        raise HTTPException(422,"Weekdays must use 0=Sunday? No: use 0=Monday through 6=Sunday")
    if not weekdays or start>=end:
        raise HTTPException(422,"Choose at least one weekday and an end time later than the start time")
    now=datetime.now(timezone.utc)
    tenant_id=_tenant(user)
    request.app.state.cassandra_session.execute(
        "INSERT INTO campaign_send_windows_by_tenant "
        "(tenant_id,enabled,timezone,start_time,end_time,weekdays_json,updated_at,updated_by) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
        (tenant_id,body.enabled,body.timezone,body.start_time,body.end_time,json.dumps(weekdays),now,UUID(user["user_id"])),
    )
    return {"enabled":body.enabled,"timezone":body.timezone,"start_time":body.start_time,"end_time":body.end_time,"weekdays":weekdays,"updated":True}


@router.post("/campaigns/{campaign_id}/schedule")
def schedule_campaign(campaign_id: str, body: ScheduleInput, request: Request, user=Depends(current_user)):
    try:
        cid = UUID(campaign_id)
    except ValueError:
        raise HTTPException(400, "Invalid campaign id")
    scheduled = body.scheduled_at
    if scheduled.tzinfo is None:
        raise HTTPException(422, "scheduled_at must include a timezone")
    scheduled = scheduled.astimezone(timezone.utc)
    if scheduled <= datetime.now(timezone.utc):
        raise HTTPException(422, "scheduled_at must be in the future")
    session, tid = request.app.state.cassandra_session, _tenant(user)
    row = session.execute(
        "SELECT status,scheduled_at,channel FROM campaigns_by_tenant WHERE tenant_id=%s AND campaign_id=%s",
        (tid, cid),
    ).one()
    if not row:
        raise HTTPException(404, "Campaign not found")
    approval=session.execute(
        "SELECT approval_status FROM campaign_approval_by_campaign WHERE tenant_id=%s AND campaign_id=%s",
        (tid,cid),
    ).one()
    if not approval or str(getattr(approval,"approval_status","")).casefold()!="approved":
        raise HTTPException(409,"Campaign approval is required before scheduling")
    if str(getattr(row,"channel","email") or "").casefold() != "email":
        raise HTTPException(503, "Only Email campaigns can be scheduled until safe idempotent provider adapters are available for other channels")
    if row.status not in ("draft", "paused", "scheduled"):
        raise HTTPException(409, "Only draft, paused or scheduled campaigns can be scheduled")
    now=datetime.now(timezone.utc)
    requested_schedule=scheduled
    scheduled,send_window=_next_campaign_send_time(session,tid,scheduled)
    if scheduled<=now:
        raise HTTPException(422,"The next permitted send-window opening must be in the future")
    if row.status == "scheduled" and row.scheduled_at is not None:
        old_scheduled = row.scheduled_at
        if old_scheduled.tzinfo is None:
            old_scheduled = old_scheduled.replace(tzinfo=timezone.utc)
        session.execute(
            "DELETE FROM campaign_schedule_due_by_shard WHERE shard=%s AND scheduled_at=%s AND campaign_id=%s",
            (cid.int % 16,old_scheduled,cid),
        )
    session.execute(
        "UPDATE campaigns_by_tenant SET status=%s,scheduled_at=%s,updated_at=%s WHERE tenant_id=%s AND campaign_id=%s",
        ("scheduled", scheduled, now, tid, cid),
    )
    session.execute(
        "INSERT INTO campaign_schedule_due_by_shard "
        "(shard,scheduled_at,campaign_id,tenant_id) VALUES (%s,%s,%s,%s)",
        (cid.int % 16,scheduled,cid,tid),
    )
    record_analytics_event(session,tid,"campaigns_scheduled","campaign.scheduled","campaign",cid,now,UUID(user["user_id"]))
    return {"campaign_id": str(cid), "status": "scheduled", "scheduled_at": scheduled.isoformat(), "requested_at": requested_schedule.isoformat(), "deferred_by_send_window": scheduled>requested_schedule, "dispatch_status": "not_dispatched"}


@router.post("/campaigns/{campaign_id}/pause")
def pause_campaign(campaign_id: str, request: Request, user=Depends(current_user)):
    try:
        cid = UUID(campaign_id)
    except ValueError:
        raise HTTPException(400, "Invalid campaign id")
    session, tid = request.app.state.cassandra_session, _tenant(user)
    row = session.execute(
        "SELECT status,scheduled_at FROM campaigns_by_tenant WHERE tenant_id=%s AND campaign_id=%s",
        (tid, cid),
    ).one()
    if not row:
        raise HTTPException(404, "Campaign not found")
    if row.status != "scheduled":
        raise HTTPException(409, "Only scheduled campaigns can be paused")
    session.execute(
        "UPDATE campaigns_by_tenant SET status=%s,updated_at=%s WHERE tenant_id=%s AND campaign_id=%s",
        ("paused", datetime.now(timezone.utc), tid, cid),
    )
    if row.scheduled_at is not None:
        scheduled = row.scheduled_at
        if scheduled.tzinfo is None:
            scheduled = scheduled.replace(tzinfo=timezone.utc)
        session.execute(
            "DELETE FROM campaign_schedule_due_by_shard WHERE shard=%s AND scheduled_at=%s AND campaign_id=%s",
            (cid.int % 16,scheduled,cid),
        )
    return {"campaign_id": str(cid), "status": "paused"}


@router.get("/campaigns/{campaign_id}/report")
def campaign_delivery_report(campaign_id: str, request: Request, user=Depends(current_user)):
    """Return a tenant-scoped delivery summary for a campaign's dispatch ledger."""
    try:
        cid = UUID(campaign_id)
    except ValueError:
        raise HTTPException(400, "Invalid campaign id")
    session, tid = request.app.state.cassandra_session, _tenant(user)
    campaign = session.execute(
        "SELECT campaign_id,name,channel,status FROM campaigns_by_tenant "
        "WHERE tenant_id=%s AND campaign_id=%s",
        (tid, cid),
    ).one()
    if not campaign:
        raise HTTPException(404, "Campaign not found")
    rows = list(session.execute(
        "SELECT status,attempt_count FROM campaign_dispatch_by_campaign "
        "WHERE tenant_id=%s AND campaign_id=%s LIMIT 5001",
        (tid, cid),
    ))
    if len(rows) > 5000:
        raise HTTPException(413, "Report exceeds 5,000 dispatches; use the paginated report export")
    counts = {key: 0 for key in ("queued", "sending", "sent", "delivered", "failed", "suppressed")}
    attempts = 0
    for item in rows:
        status = str(item.status or "queued")
        if status in counts:
            counts[status] += 1
        attempts += int(item.attempt_count or 0)
    total = len(rows)
    completed = counts["delivered"] + counts["failed"] + counts["suppressed"]
    return {
        "campaign_id": str(cid),
        "campaign_name": campaign.name,
        "channel": campaign.channel,
        "campaign_status": campaign.status,
        "total_recipients": total,
        "pending": counts["queued"] + counts["sending"],
        "attempts": attempts,
        "counts": counts,
        "delivered_rate": round(counts["delivered"] / total, 4) if total else 0.0,
        "completion_rate": round(completed / total, 4) if total else 0.0,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "notice": "Delivery metrics include only dispatch records and provider callbacks recorded by VYTRON.",
    }


@router.get("/campaigns/{campaign_id}/delivery-operations")
def campaign_delivery_operations(
    campaign_id: str,
    request: Request,
    user=Depends(owner),
    limit: int = 100,
    offset: int = 0,
    state: str = "all",
):
    """Owner-only callback reconciliation diagnostics for one tenant campaign."""
    if limit < 1 or limit > 500:
        raise HTTPException(422, "limit must be between 1 and 500")
    if offset < 0 or offset > 100000:
        raise HTTPException(422, "offset must be between 0 and 100000")
    if state not in {"all", "processed", "pending", "stale", "dead_letter"}:
        raise HTTPException(422, "state must be all, processed, pending, stale or dead_letter")
    try:
        cid = UUID(campaign_id)
    except ValueError:
        raise HTTPException(400, "Invalid campaign id")
    session, tid = request.app.state.cassandra_session, _tenant(user)
    campaign = session.execute(
        "SELECT campaign_id,name,channel,status FROM campaigns_by_tenant "
        "WHERE tenant_id=%s AND campaign_id=%s",
        (tid, cid),
    ).one()
    if not campaign:
        raise HTTPException(404, "Campaign not found")

    dispatches = list(session.execute(
        "SELECT dispatch_id,status FROM campaign_dispatch_by_campaign "
        "WHERE tenant_id=%s AND campaign_id=%s LIMIT 5001",
        (tid, cid),
    ))
    if len(dispatches) > MAX_CAMPAIGN_DISPATCHES:
        raise HTTPException(
            413,
            "Campaign has more than 5,000 dispatches; narrow the campaign before inspecting callback diagnostics",
        )

    now = datetime.now(timezone.utc)
    stale_before = now - timedelta(minutes=5)
    pending = 0
    stale = 0
    processed = 0
    terminal = 0
    errors = 0
    attempts = 0
    items = []
    callback_rows_seen = 0
    replay_history_rows_seen = 0
    for dispatch in dispatches:
        remaining_callback_rows = MAX_CAMPAIGN_CALLBACK_EVENTS - callback_rows_seen
        events = list(session.execute(
            "SELECT provider_event_id,event_type,occurred_at,received_at,processed,terminal,attempts,last_error,"
            "payload_json,replay_count,last_replayed_at "
            "FROM campaign_delivery_event_processing_by_dispatch "
            "WHERE tenant_id=%s AND dispatch_id=%s LIMIT %s",
            (tid, dispatch.dispatch_id, remaining_callback_rows + 1),
        ))
        if len(events) > remaining_callback_rows:
            raise HTTPException(
                413,
                "Campaign has more than 10,000 callback events; narrow the campaign before inspecting callback diagnostics",
            )
        callback_rows_seen += len(events)

        remaining_replay_rows = MAX_CAMPAIGN_REPLAY_HISTORY_ROWS - replay_history_rows_seen
        replay_rows = list(session.execute(
            "SELECT replay_id,provider_event_id,requested_by,reason,requested_at,status,completed_at,outcome,last_error "
            "FROM campaign_delivery_replay_history_by_dispatch "
            "WHERE tenant_id=%s AND dispatch_id=%s LIMIT %s",
            (tid, dispatch.dispatch_id, min(100, remaining_replay_rows + 1)),
        ))
        if len(replay_rows) > remaining_replay_rows:
            raise HTTPException(
                413,
                "Campaign has more than 10,000 replay history records; narrow the campaign before inspecting callback diagnostics",
            )
        replay_history_rows_seen += len(replay_rows)
        for event in events:
            claim = session.execute(
                "SELECT worker_id,lease_until,attempts FROM campaign_delivery_event_claims_by_dispatch "
                "WHERE tenant_id=%s AND dispatch_id=%s AND provider_event_id=%s",
                (tid, dispatch.dispatch_id, event.provider_event_id),
            ).one()
            event_attempts = max(
                int(event.attempts or 0),
                int(getattr(claim, "attempts", 0) or 0) if claim else 0,
            )
            attempts += event_attempts
            is_processed = bool(event.processed)
            is_terminal = bool(getattr(event, "terminal", False))
            if is_processed:
                processed += 1
            elif is_terminal:
                terminal += 1
            else:
                pending += 1
            last_error = str(event.last_error)[:500] if event.last_error else None
            if last_error:
                errors += 1
            received_at = getattr(event, "received_at", None) or event.occurred_at
            if received_at and received_at.tzinfo is None:
                received_at = received_at.replace(tzinfo=timezone.utc)
            is_stale = not is_processed and not is_terminal and received_at and received_at < stale_before
            if is_stale:
                stale += 1
            active_until = getattr(claim, "lease_until", None) if claim else None
            if active_until and active_until.tzinfo is None:
                active_until = active_until.replace(tzinfo=timezone.utc)
            if active_until and active_until <= now:
                active_until = None
            items.append({
                "dispatch_id": str(dispatch.dispatch_id),
                "dispatch_status": str(dispatch.status or "queued"),
                "provider_event_id": str(event.provider_event_id),
                "event_type": str(event.event_type),
                "occurred_at": event.occurred_at.isoformat() if event.occurred_at else None,
                "received_at": received_at.isoformat() if received_at else None,
                "processed": is_processed,
                "terminal": is_terminal,
                "state": (
                    "processed" if is_processed
                    else "dead_letter" if is_terminal
                    else "stale" if is_stale
                    else "pending"
                ),
                "attempts": event_attempts,
                "replay_count": int(getattr(event, "replay_count", 0) or 0),
                "last_replayed_at": (
                    event.last_replayed_at.isoformat()
                    if getattr(event, "last_replayed_at", None) else None
                ),
                "replays": [
                    {
                        "replay_id": str(replay.replay_id),
                        "requested_by": str(replay.requested_by) if replay.requested_by else None,
                        "reason": replay.reason,
                        "requested_at": replay.requested_at.isoformat() if replay.requested_at else None,
                        "status": replay.status,
                        "completed_at": replay.completed_at.isoformat() if replay.completed_at else None,
                        "outcome": replay.outcome,
                        "last_error": replay.last_error,
                    }
                    for replay in replay_rows
                    if replay.provider_event_id == event.provider_event_id
                ],
                "last_error": last_error,
                "lease_owner": getattr(claim, "worker_id", None) if active_until else None,
                "lease_until": active_until.isoformat() if active_until else None,
                "retry_after": (
                    active_until.isoformat()
                    if active_until and claim and not getattr(claim, "worker_id", None)
                    else None
                ),
            })
    items.sort(
        key=lambda item: item["occurred_at"] or "",
        reverse=True,
    )
    if state != "all":
        items = [item for item in items if item["state"] == state]
    return {
        "campaign_id": str(cid),
        "campaign_name": campaign.name,
        "campaign_channel": campaign.channel,
        "campaign_status": campaign.status,
        "dispatch_count": len(dispatches),
        "callback_event_count": processed + pending + terminal,
        "processed_events": processed,
        "pending_events": pending,
        "terminal_events": terminal,
        "stale_events": stale,
        "events_with_errors": errors,
        "total_processing_attempts": attempts,
        "total_items": len(items),
        "limit": limit,
        "offset": offset,
        "state_filter": state,
        "has_more": offset + limit < len(items),
        "items": items[offset:offset + limit],
        "generated_at": now.isoformat(),
        "stale_after_seconds": 300,
        "notice": "Diagnostics are tenant-scoped. Pending and stale events are not proof of provider delivery; they reflect callback processing state recorded by VYTRON.",
    }


@router.post("/campaigns/{campaign_id}/delivery-replays", status_code=202)
def request_campaign_delivery_replay(
    campaign_id: str,
    body: DeliveryReplayInput,
    request: Request,
    user=Depends(owner),
):
    """Queue an owner-authorized replay of one terminal, verified callback."""
    try:
        cid = UUID(campaign_id)
        dispatch_id = UUID(body.dispatch_id)
    except ValueError:
        raise HTTPException(400, "Invalid campaign or dispatch id")

    session, tid = request.app.state.cassandra_session, _tenant(user)
    campaign = session.execute(
        "SELECT campaign_id FROM campaigns_by_tenant "
        "WHERE tenant_id=%s AND campaign_id=%s",
        (tid, cid),
    ).one()
    if not campaign:
        raise HTTPException(404, "Campaign not found")

    dispatch = session.execute(
        "SELECT dispatch_id FROM campaign_dispatch_by_campaign "
        "WHERE tenant_id=%s AND campaign_id=%s AND dispatch_id=%s",
        (tid, cid, dispatch_id),
    ).one()
    if not dispatch:
        raise HTTPException(404, "Dispatch not found in this campaign")

    event = session.execute(
        "SELECT provider,processed,terminal,payload_json "
        "FROM campaign_delivery_event_processing_by_dispatch "
        "WHERE tenant_id=%s AND dispatch_id=%s AND provider_event_id=%s",
        (tid, dispatch_id, body.provider_event_id),
    ).one()
    if not event:
        raise HTTPException(404, "Delivery callback not found")
    if bool(event.processed):
        raise HTTPException(409, "This delivery callback has already been processed")
    if not bool(getattr(event, "terminal", False)):
        raise HTTPException(409, "Only dead-letter callbacks can be replayed")

    payload = None
    payload_json = getattr(event, "payload_json", None)
    if payload_json:
        try:
            payload = json.loads(payload_json)
        except (TypeError, ValueError):
            payload = None
    if payload is None:
        # Older installations may have dead letters created before the
        # processing ledger retained its own normalized payload.
        history = session.execute(
            "SELECT provider_event_id,payload_json FROM campaign_delivery_events_by_dispatch "
            "WHERE tenant_id=%s AND dispatch_id=%s",
            (tid, dispatch_id),
        )
        for record in history:
            if record.provider_event_id == body.provider_event_id:
                try:
                    payload = json.loads(record.payload_json)
                except (TypeError, ValueError):
                    payload = None
                break
    if not isinstance(payload, dict):
        raise HTTPException(
            409,
            "The verified callback payload is unavailable; this legacy dead letter cannot be replayed safely",
        )

    active_replays = session.execute(
        "SELECT provider_event_id,status FROM campaign_delivery_replay_history_by_dispatch "
        "WHERE tenant_id=%s AND dispatch_id=%s LIMIT 100",
        (tid, dispatch_id),
    )
    if any(
        item.provider_event_id == body.provider_event_id
        and item.status in ("queued", "retrying")
        for item in active_replays
    ):
        raise HTTPException(409, "A replay for this callback is already queued or running")

    try:
        replay_id = enqueue_delivery_event_replay(
            session,
            tid,
            cid,
            dispatch_id,
            body.provider_event_id,
            payload,
            UUID(user["user_id"]),
            body.reason,
        )
    except (DispatchBlocked, ValueError) as exc:
        raise HTTPException(409, str(exc)) from exc

    return {
        "campaign_id": str(cid),
        "dispatch_id": str(dispatch_id),
        "provider_event_id": body.provider_event_id,
        "replay_id": str(replay_id),
        "status": "queued",
        "notice": "The verified callback was queued for reprocessing. No provider message will be sent.",
    }


def _resolve_campaign_recipients(session, tenant_id, audience):
    """Resolve a bounded, deduplicated recipient set inside one tenant."""
    if not isinstance(audience, dict):
        raise HTTPException(422, "Campaign audience must be an object")
    if audience.get("segment_id"):
        _, contacts = resolve_segment(session, tenant_id, audience["segment_id"])
        if len(contacts) > MAX_CAMPAIGN_DISPATCHES:
            raise HTTPException(
                422,
                f"Campaign audience exceeds the {MAX_CAMPAIGN_DISPATCHES}-recipient dispatch limit; narrow the segment",
            )
        selected = contacts
    else:
        contact_ids = audience.get("contact_ids", [])
        if not isinstance(contact_ids, list) or not contact_ids:
            raise HTTPException(422, "Campaign audience must include segment_id or contact_ids")
        if len(contact_ids) > MAX_CAMPAIGN_DISPATCHES:
            raise HTTPException(422, f"Campaign dispatch supports at most {MAX_CAMPAIGN_DISPATCHES} recipients")
        selected = []
        seen = set()
        for raw_id in contact_ids:
            try:
                contact_id = UUID(str(raw_id))
            except (TypeError, ValueError):
                raise HTTPException(422, "Campaign audience contains an invalid contact ID")
            if contact_id in seen:
                continue
            seen.add(contact_id)
            contact = session.execute(
                "SELECT contact_id,full_name,email,phone FROM contacts_by_tenant "
                "WHERE tenant_id=%s AND contact_id=%s",
                (tenant_id,contact_id),
            ).one()
            if contact:
                selected.append(contact)
    deduped = []
    seen_ids = set()
    for contact in selected:
        contact_id = getattr(contact,"contact_id",None)
        if contact_id and contact_id not in seen_ids:
            seen_ids.add(contact_id)
            deduped.append(contact)
    if len(deduped) > MAX_CAMPAIGN_DISPATCHES:
        raise HTTPException(422, f"Campaign dispatch supports at most {MAX_CAMPAIGN_DISPATCHES} unique recipients")
    return deduped


@router.post("/campaigns/{campaign_id}/submit-approval", status_code=202)
def submit_campaign_for_approval(campaign_id: str, body: CampaignApprovalDecisionInput, request: Request, user=Depends(current_user)):
    try:
        cid=UUID(campaign_id)
    except ValueError:
        raise HTTPException(400,"Invalid campaign id")
    session=request.app.state.cassandra_session
    tenant_id=_tenant(user)
    campaign=session.execute(
        "SELECT status FROM campaigns_by_tenant WHERE tenant_id=%s AND campaign_id=%s",
        (tenant_id,cid),
    ).one()
    if not campaign:
        raise HTTPException(404,"Campaign not found")
    if str(campaign.status or "").casefold() not in {"draft","scheduled","paused"}:
        raise HTTPException(409,"Only draft, scheduled or paused campaigns can request approval")
    existing=session.execute(
        "SELECT approval_status FROM campaign_approval_by_campaign WHERE tenant_id=%s AND campaign_id=%s",
        (tenant_id,cid),
    ).one()
    current=str(getattr(existing,"approval_status","not_submitted") if existing else "not_submitted").casefold()
    if current=="pending":
        raise HTTPException(409,"Campaign approval is already pending")
    if current=="approved":
        raise HTTPException(409,"Campaign is already approved")
    now=datetime.now(timezone.utc)
    actor=UUID(user["user_id"])
    if existing:
        changed=session.execute(
            "UPDATE campaign_approval_by_campaign SET approval_status=%s,requested_by=%s,requested_at=%s,"
            "approved_by=%s,approved_at=%s,decision_note=%s "
            "WHERE tenant_id=%s AND campaign_id=%s IF approval_status=%s",
            ("pending",actor,now,None,None,body.note,tenant_id,cid,current),
        ).one()
        if not bool(getattr(changed,"applied",False)):
            raise HTTPException(409,"Approval state changed; reload the campaign")
    else:
        changed=session.execute(
            "INSERT INTO campaign_approval_by_campaign "
            "(tenant_id,campaign_id,approval_status,requested_by,requested_at,approved_by,approved_at,decision_note) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
            (tenant_id,cid,"pending",actor,now,None,None,body.note),
        ).one()
        if not bool(getattr(changed,"applied",False)):
            raise HTTPException(409,"Approval request was submitted concurrently")
    session.execute(
        "INSERT INTO campaign_approval_events_by_tenant "
        "(tenant_id,campaign_id,created_at,event_id,actor_id,action,note) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s)",
        (tenant_id,cid,now,uuid4(),actor,"submitted",body.note),
    )
    return {"campaign_id":str(cid),"approval_status":"pending"}


def _campaign_approval_decision(campaign_id, body, request, user, approve):
    if user.get("role") not in {"owner","admin"}:
        raise HTTPException(403,"Workspace owner or admin approval is required")
    try:
        cid=UUID(campaign_id)
    except ValueError:
        raise HTTPException(400,"Invalid campaign id")
    session=request.app.state.cassandra_session
    tenant_id=_tenant(user)
    approval=session.execute(
        "SELECT approval_status FROM campaign_approval_by_campaign WHERE tenant_id=%s AND campaign_id=%s",
        (tenant_id,cid),
    ).one()
    if not approval:
        raise HTTPException(404,"Campaign approval request not found")
    if str(approval.approval_status or "").casefold()!="pending":
        raise HTTPException(409,"Only pending campaign approvals can be decided")
    now=datetime.now(timezone.utc)
    actor=UUID(user["user_id"])
    status="approved" if approve else "rejected"
    changed=session.execute(
        "UPDATE campaign_approval_by_campaign SET approval_status=%s,approved_by=%s,approved_at=%s,decision_note=%s "
        "WHERE tenant_id=%s AND campaign_id=%s IF approval_status=%s",
        (status,actor,now,body.note,tenant_id,cid,"pending"),
    ).one()
    if not bool(getattr(changed,"applied",False)):
        raise HTTPException(409,"Approval state changed; refresh the campaign")
    session.execute(
        "INSERT INTO campaign_approval_events_by_tenant "
        "(tenant_id,campaign_id,created_at,event_id,actor_id,action,note) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s)",
        (tenant_id,cid,now,uuid4(),actor,status,body.note),
    )
    return {"campaign_id":str(cid),"approval_status":status,"approved_by":str(actor) if approve else None}


@router.post("/campaigns/{campaign_id}/approve")
def approve_campaign(campaign_id: str, body: CampaignApprovalDecisionInput, request: Request, user=Depends(current_user)):
    return _campaign_approval_decision(campaign_id,body,request,user,True)


@router.post("/campaigns/{campaign_id}/reject")
def reject_campaign(campaign_id: str, body: CampaignApprovalDecisionInput, request: Request, user=Depends(current_user)):
    return _campaign_approval_decision(campaign_id,body,request,user,False)


@router.get("/campaigns/{campaign_id}/approval-history")
def campaign_approval_history(campaign_id: str, request: Request, user=Depends(current_user)):
    try:
        cid=UUID(campaign_id)
    except ValueError:
        raise HTTPException(400,"Invalid campaign id")
    session=request.app.state.cassandra_session
    tenant_id=_tenant(user)
    if not session.execute(
        "SELECT campaign_id FROM campaigns_by_tenant WHERE tenant_id=%s AND campaign_id=%s",
        (tenant_id,cid),
    ).one():
        raise HTTPException(404,"Campaign not found")
    rows=session.execute(
        "SELECT created_at,event_id,actor_id,action,note FROM campaign_approval_events_by_tenant "
        "WHERE tenant_id=%s AND campaign_id=%s LIMIT 50",
        (tenant_id,cid),
    )
    return {"items":[
        {"created_at":row.created_at.isoformat(),"event_id":str(row.event_id),
         "actor_id":str(row.actor_id),"action":row.action,"note":row.note}
        for row in rows
    ]}


@router.post("/campaigns/{campaign_id}/launch", status_code=202)
def launch_campaign(campaign_id: str, request: Request, user=Depends(current_user)):
    """Queue approved and consented Resend Email recipients; never sends in the API process."""
    try:
        cid = UUID(campaign_id)
    except (TypeError, ValueError):
        raise HTTPException(400, "Invalid campaign id")
    session, tid = request.app.state.cassandra_session, _tenant(user)
    campaign = session.execute(
        "SELECT name,channel,audience_json,content_json,status,scheduled_at "
        "FROM campaigns_by_tenant WHERE tenant_id=%s AND campaign_id=%s",
        (tid,cid),
    ).one()
    if not campaign:
        raise HTTPException(404, "Campaign not found")
    approval=session.execute(
        "SELECT approval_status,approved_by FROM campaign_approval_by_campaign "
        "WHERE tenant_id=%s AND campaign_id=%s",
        (tid,cid),
    ).one()
    if (
        not approval
        or str(getattr(approval,"approval_status","")).casefold()!="approved"
        or not getattr(approval,"approved_by",None)
    ):
        raise HTTPException(409,"Owner/admin approval is required before campaign launch")

    channel = str(campaign.channel or "").casefold()
    if channel != "email":
        raise HTTPException(
            503,
            "This channel is not dispatch-enabled. WhatsApp, Telegram and SMS remain blocked until approved provider adapters with safe idempotency are installed.",
        )
    status = str(campaign.status or "").casefold()
    now = datetime.now(timezone.utc)
    if status not in {"draft","scheduled","sending"}:
        raise HTTPException(409, "Only draft, scheduled or already-sending campaigns can be launched")
    scheduled_at = campaign.scheduled_at
    if status != "sending":
        next_allowed,window_config=_next_campaign_send_time(session,tid,now)
        if window_config["enabled"] and next_allowed>now:
            if status=="scheduled":
                existing_time=scheduled_at or now
                if existing_time.tzinfo is None:
                    existing_time=existing_time.replace(tzinfo=timezone.utc)
                session.execute(
                    "DELETE FROM campaign_schedule_due_by_shard WHERE shard=%s AND scheduled_at=%s AND campaign_id=%s",
                    (cid.int % 16,existing_time,cid),
                )
                session.execute(
                    "UPDATE campaigns_by_tenant SET scheduled_at=%s,updated_at=%s WHERE tenant_id=%s AND campaign_id=%s IF status=%s",
                    (next_allowed,now,tid,cid,"scheduled"),
                )
                session.execute(
                    "INSERT INTO campaign_schedule_due_by_shard (shard,scheduled_at,campaign_id,tenant_id) VALUES (%s,%s,%s,%s)",
                    (cid.int % 16,next_allowed,cid,tid),
                )
                raise HTTPException(409,"Campaign deferred to the next permitted send window: "+next_allowed.isoformat())
            raise HTTPException(409,"Campaign send window is closed. Next permitted time: "+next_allowed.isoformat())
    if status == "scheduled" and scheduled_at is not None:
        if scheduled_at.tzinfo is None:
            scheduled_at = scheduled_at.replace(tzinfo=timezone.utc)
        if scheduled_at > now:
            raise HTTPException(409, "Campaign is scheduled for a future time")

    provider = load_tenant_provider_config(session,tid,"email")
    if not provider or not provider.get("enabled") or str(provider.get("provider") or "").casefold() != "resend":
        raise HTTPException(503, "Enable the tenant's Resend Email provider before launching this campaign")
    try:
        adapter = create_tenant_resend_email_adapter(
            session,tid,EnvironmentCampaignSecretResolver()
        )
    except DispatchBlocked as exc:
        raise HTTPException(503, "Resend credentials are not configured for this workspace") from exc
    if not bool(getattr(adapter,"supports_idempotency",False)):
        raise HTTPException(503, "Configured Email adapter does not provide provider-side idempotency")
    if not str(getattr(adapter,"webhook_secret","")).startswith("whsec_"):
        raise HTTPException(503, "Configure the Resend webhook signing secret before launching Email campaigns")

    try:
        content = json.loads(campaign.content_json or "{}")
        audience = json.loads(campaign.audience_json or "{}")
    except (TypeError,ValueError) as exc:
        raise HTTPException(422, "Campaign audience or content is invalid JSON") from exc
    if not isinstance(content,dict) or not isinstance(audience,dict):
        raise HTTPException(422, "Campaign audience and content must be JSON objects")
    template = check_approved_template(session,tid,"email",content)
    if not template.eligible or not template.template_id:
        raise HTTPException(409, "An approved tenant-owned Email template is required before dispatch")

    contacts = _resolve_campaign_recipients(session,tid,audience)
    if not contacts:
        raise HTTPException(409, "Campaign audience resolved to no existing contacts")

    if status != "sending":
        changed = session.execute(
            "UPDATE campaigns_by_tenant SET status=%s,updated_at=%s "
            "WHERE tenant_id=%s AND campaign_id=%s IF status=%s",
            ("sending",now,tid,cid,status),
        ).one()
        if not bool(getattr(changed,"applied",False)):
            current = session.execute(
                "SELECT status FROM campaigns_by_tenant WHERE tenant_id=%s AND campaign_id=%s",
                (tid,cid),
            ).one()
            if not current or str(current.status or "").casefold() != "sending":
                raise HTTPException(409, "Campaign status changed; reload and try again")

    queued = 0
    already_reserved = 0
    suppressed = 0
    invalid_address = 0
    for contact in contacts:
        contact_id = contact.contact_id
        consent = check_recipient_consent(session,tid,contact_id,"email")
        if not consent.eligible:
            suppressed += 1
            continue
        recipient = str(getattr(contact,"email",None) or "").strip()
        if not recipient:
            invalid_address += 1
            continue
        try:
            reservation = reserve_dispatch(
                session,
                tid,
                cid,
                contact_id,
                "email",
                {"template_id":str(template.template_id)},
                now=now,
            )
        except (DispatchBlocked,ValueError) as exc:
            # Partial reservations remain durable; a repeat launch safely
            # resumes the same recipients via the stable tenant/campaign/contact key.
            raise HTTPException(
                503,
                f"Dispatch queueing stopped after {queued + already_reserved} reservations. Retry launch to resume safely: {exc}",
            ) from exc
        if reservation.created:
            queued += 1
        else:
            already_reserved += 1

    if scheduled_at is not None:
        due = scheduled_at
        if due.tzinfo is None:
            due = due.replace(tzinfo=timezone.utc)
        session.execute(
            "DELETE FROM campaign_schedule_due_by_shard WHERE shard=%s AND scheduled_at=%s AND campaign_id=%s",
            (cid.int % 16,due,cid),
        )
    record_analytics_event(
        session,tid,"campaigns_launched","campaign.launched","campaign",cid,now,
        UUID(user["user_id"]),
    )
    return {
        "campaign_id":str(cid),
        "status":"sending",
        "channel":"email",
        "provider":"resend",
        "audience_count":len(contacts),
        "queued_count":queued,
        "already_reserved_count":already_reserved,
        "suppressed_count":suppressed,
        "missing_email_count":invalid_address,
        "dispatch_status":"queued",
        "notice":"Dispatches were durably queued. The isolated Resend sender worker performs external sends and verified Resend callbacks update delivery state.",
    }

@router.post("/campaigns/{campaign_id}/resume")
def resume_campaign(campaign_id: str, request: Request, user=Depends(current_user)):
    try:
        cid = UUID(campaign_id)
    except ValueError:
        raise HTTPException(400, "Invalid campaign id")
    session, tid = request.app.state.cassandra_session, _tenant(user)
    row = session.execute(
        "SELECT status,scheduled_at FROM campaigns_by_tenant WHERE tenant_id=%s AND campaign_id=%s",
        (tid, cid),
    ).one()
    if not row:
        raise HTTPException(404, "Campaign not found")
    approval=session.execute(
        "SELECT approval_status,approved_by FROM campaign_approval_by_campaign WHERE tenant_id=%s AND campaign_id=%s",
        (tid,cid),
    ).one()
    if not approval or getattr(approval,"approval_status",None)!="approved" or not getattr(approval,"approved_by",None):
        raise HTTPException(409,"Owner/admin approval is required before campaign resume")
    if row.status != "paused":
        raise HTTPException(409, "Only paused campaigns can be resumed")
    if row.scheduled_at is None:
        raise HTTPException(409, "The campaign has no scheduled time; choose a new schedule")
    resumed_time = row.scheduled_at
    if resumed_time.tzinfo is None:
        resumed_time = resumed_time.replace(tzinfo=timezone.utc)
    if resumed_time <= datetime.now(timezone.utc):
        raise HTTPException(409, "The scheduled time has passed; choose a new schedule")
    session.execute(
        "UPDATE campaigns_by_tenant SET status=%s,updated_at=%s WHERE tenant_id=%s AND campaign_id=%s",
        ("scheduled", datetime.now(timezone.utc), tid, cid),
    )
    scheduled = row.scheduled_at
    if scheduled.tzinfo is None:
        scheduled = scheduled.replace(tzinfo=timezone.utc)
    session.execute(
        "INSERT INTO campaign_schedule_due_by_shard "
        "(shard,scheduled_at,campaign_id,tenant_id) VALUES (%s,%s,%s,%s)",
        (cid.int % 16,scheduled,cid,tid),
    )
    return {"campaign_id": str(cid), "status": "scheduled", "dispatch_status": "not_dispatched"}




@router.get("/campaigns/{campaign_id}/delivery-operations.csv")
def export_campaign_delivery_operations_csv(
    campaign_id: str,
    request: Request,
    user=Depends(owner),
    offset: int = 0,
    limit: int = 500,
    state: str = "all",
):
    """Export one bounded page of owner-only, tenant-scoped callback diagnostics."""
    result = campaign_delivery_operations(
        campaign_id,
        request,
        user=user,
        limit=limit,
        offset=offset,
        state=state,
    )
    output = StringIO()
    csv_writer = csv.writer(output, lineterminator="\r\n")
    columns = (
        "campaign_id", "campaign_name", "channel", "campaign_status",
        "generated_at", "state", "dispatch_id", "dispatch_status",
        "provider_event_id", "event_type", "occurred_at", "received_at",
        "processed", "terminal", "attempts", "replay_count",
        "last_replayed_at", "lease_owner", "lease_until", "retry_after",
        "last_error", "replay_history",
    )
    csv_writer.writerow(columns)

    def safe_cell(value):
        if value is None:
            return ""
        text_value = str(value)
        formula_check = text_value.lstrip(" \\t\\r\\n")
        if formula_check.startswith(("=", "+", "-", "@")):
            return "'" + text_value
        return text_value

    for item in result["items"]:
        replay_history = " | ".join(
            ":".join(
                str(part or "")
                for part in (
                    replay.get("status"),
                    replay.get("outcome"),
                    replay.get("requested_at"),
                    replay.get("reason"),
                    replay.get("last_error"),
                )
            )
            for replay in item.get("replays", [])
        )
        row = (
            result["campaign_id"], result["campaign_name"],
            result["campaign_channel"], result["campaign_status"],
            result["generated_at"], item["state"], item["dispatch_id"],
            item["dispatch_status"], item["provider_event_id"],
            item["event_type"], item["occurred_at"], item["received_at"],
            item["processed"], item["terminal"], item["attempts"],
            item["replay_count"], item["last_replayed_at"],
            item["lease_owner"], item["lease_until"], item["retry_after"],
            item["last_error"], replay_history,
        )
        csv_writer.writerow([safe_cell(value) for value in row])

    filename = f"vytron-campaign-{result['campaign_id']}-delivery-operations.csv"
    return Response(
        content=output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
            "X-Exported-Rows": str(len(result["items"])),
            "X-Total-Matching-Rows": str(result["total_items"]),
        },
    )
