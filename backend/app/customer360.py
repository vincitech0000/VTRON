from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from .auth import current_user

router = APIRouter()

def _json_row(row):
    if row is None:
        return None
    result = {}
    for key in row._fields:
        value = getattr(row, key)
        if isinstance(value, (UUID, datetime, Decimal)):
            value = str(value)
        elif isinstance(value, set):
            value = sorted(value)
        result[key] = value
    return result

@router.get("/contacts/{contact_id}/360")
def customer_360(
    contact_id: str,
    request: Request,
    limit: int = Query(50, ge=1, le=200),
    user=Depends(current_user),
):
    try:
        cid = UUID(contact_id)
    except (ValueError, TypeError):
        raise HTTPException(400, "Invalid contact id")
    tid = UUID(user["tenant_id"])
    session = request.app.state.cassandra_session
    contact = session.execute(
        "SELECT * FROM contacts_by_tenant WHERE tenant_id=%s AND contact_id=%s",
        (tid, cid),
    ).one()
    if contact is None:
        raise HTTPException(404, "Contact not found")

    def related(query):
        return [_json_row(row) for row in session.execute(query, (tid, cid, limit))]

    deals = related("SELECT * FROM deals_by_contact WHERE tenant_id=%s AND contact_id=%s LIMIT %s")
    tasks = related("SELECT * FROM tasks_by_contact WHERE tenant_id=%s AND contact_id=%s LIMIT %s")
    conversations = related("SELECT * FROM conversations_by_contact WHERE tenant_id=%s AND contact_id=%s LIMIT %s")
    activity = related("SELECT * FROM customer_activity_by_contact WHERE tenant_id=%s AND contact_id=%s LIMIT %s")
    return {
        "contact": _json_row(contact),
        "deals": deals,
        "tasks": tasks,
        "conversations": conversations,
        "activity": activity,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
