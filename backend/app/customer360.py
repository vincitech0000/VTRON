from datetime import datetime, timezone
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from .auth import current_user

router = APIRouter()

def _json_row(row):
    if row is None:
        return None
    result = {}
    for key in row._fields:
        value = getattr(row, key)
        if isinstance(value, (UUID, datetime)):
            value = str(value)
        elif isinstance(value, set):
            value = sorted(value)
        result[key] = value
    return result

def record_activity(session, tenant_id, contact_id, event_type, title, description=None, related_id=None, channel=None, actor_id=None):
    if not contact_id:
        return
    now = datetime.now(timezone.utc)
    session.execute(
        "INSERT INTO customer_activity_by_contact (tenant_id,contact_id,occurred_at,event_id,event_type,title,description,related_id,channel,actor_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (tenant_id, contact_id, now, uuid4(), event_type, title[:200], (description or "")[:1000], related_id, channel, actor_id),
    )

@router.get("/contacts/{contact_id}/360")
def customer_360(
    contact_id: str,
    request: Request,
    limit: int = Query(50, ge=1, le=200),
    user=Depends(current_user),
):
    try:
        cid = UUID(contact_id)
    except ValueError:
        raise HTTPException(400, "Invalid contact id")
    tid = UUID(user["tenant_id"])
    session = request.app.state.cassandra_session
    contact = session.execute(
        "SELECT * FROM contacts_by_tenant WHERE tenant_id=%s AND contact_id=%s",
        (tid, cid),
    ).one()
    if not contact:
        raise HTTPException(404, "Contact not found")
    deals = session.execute(
        "SELECT * FROM deals_by_contact WHERE tenant_id=%s AND contact_id=%s LIMIT %s",
        (tid, cid, limit),
    )
    tasks = session.execute(
        "SELECT * FROM tasks_by_contact WHERE tenant_id=%s AND contact_id=%s LIMIT %s",
        (tid, cid, limit),
    )
    conversations = session.execute(
        "SELECT * FROM conversations_by_contact WHERE tenant_id=%s AND contact_id=%s LIMIT %s",
        (tid, cid, limit),
    )
    activity = session.execute(
        "SELECT * FROM customer_activity_by_contact WHERE tenant_id=%s AND contact_id=%s LIMIT %s",
        (tid, cid, limit),
    )
    return {
        "contact": _json_row(contact),
        "deals": [_json_row(row) for row in deals],
        "tasks": [_json_row(row) for row in tasks],
        "conversations": [_json_row(row) for row in conversations],
        "activity": [_json_row(row) for row in activity],
    }
