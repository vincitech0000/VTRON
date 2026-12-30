import csv
import json
from datetime import datetime, timedelta, timezone
from io import StringIO
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from .auth import current_user, owner
from .telemetry import record_analytics_event
from .segments import resolve_segment
from .campaign_dispatch import DispatchBlocked, enqueue_delivery_event_replay

router = APIRouter()

MAX_CAMPAIGN_DISPATCHES = 5000
MAX_CAMPAIGN_CALLBACK_EVENTS = 10000
MAX_CAMPAIGN_REPLAY_HISTORY_ROWS = 10000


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


class ScheduleInput(BaseModel):
    scheduled_at: datetime


class DeliveryReplayInput(BaseModel):
    dispatch_id: str
    provider_event_id: str = Field(min_length=1, max_length=255)
    reason: str | None = Field(default=None, max_length=500)


@router.get("/campaigns")
def list_campaigns(request: Request, limit: int = Query(50, ge=1, le=200), user=Depends(current_user)):
    rows = request.app.state.cassandra_session.execute(
        "SELECT * FROM campaigns_by_tenant WHERE tenant_id=%s LIMIT %s",
        (_tenant(user), limit),
    )
    return {"items": [_serialize(row) for row in rows]}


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
    return _serialize(row)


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
        "SELECT status FROM campaigns_by_tenant WHERE tenant_id=%s AND campaign_id=%s",
        (tid, cid),
    ).one()
    if not row:
        raise HTTPException(404, "Campaign not found")
    if row.status not in ("draft", "paused", "scheduled"):
        raise HTTPException(409, "Only draft, paused or scheduled campaigns can be scheduled")
    now=datetime.now(timezone.utc)
    session.execute(
        "UPDATE campaigns_by_tenant SET status=%s,scheduled_at=%s,updated_at=%s WHERE tenant_id=%s AND campaign_id=%s",
        ("scheduled", scheduled, now, tid, cid),
    )
    record_analytics_event(session,tid,"campaigns_scheduled","campaign.scheduled","campaign",cid,now,UUID(user["user_id"]))
    return {"campaign_id": str(cid), "status": "scheduled", "scheduled_at": scheduled.isoformat(), "dispatch_status": "not_dispatched"}


@router.post("/campaigns/{campaign_id}/pause")
def pause_campaign(campaign_id: str, request: Request, user=Depends(current_user)):
    try:
        cid = UUID(campaign_id)
    except ValueError:
        raise HTTPException(400, "Invalid campaign id")
    session, tid = request.app.state.cassandra_session, _tenant(user)
    row = session.execute(
        "SELECT status FROM campaigns_by_tenant WHERE tenant_id=%s AND campaign_id=%s",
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


@router.post("/campaigns/{campaign_id}/launch")
def launch_campaign(campaign_id: str, request: Request, user=Depends(current_user)):
    raise HTTPException(
        503,
        "Campaign dispatch is not enabled. Configure approved channel providers, per-channel consent enforcement, idempotent queueing and delivery webhooks first.",
    )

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
    if row.status != "paused":
        raise HTTPException(409, "Only paused campaigns can be resumed")
    if row.scheduled_at is None or row.scheduled_at <= datetime.now(timezone.utc):
        raise HTTPException(409, "The scheduled time has passed; choose a new schedule")
    session.execute(
        "UPDATE campaigns_by_tenant SET status=%s,updated_at=%s WHERE tenant_id=%s AND campaign_id=%s",
        ("scheduled", datetime.now(timezone.utc), tid, cid),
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
