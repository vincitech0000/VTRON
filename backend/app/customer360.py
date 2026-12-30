import base64
import binascii
from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID
from cassandra.query import SimpleStatement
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
    activity_cursor: str | None = None,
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
    statement=SimpleStatement(
        "SELECT * FROM customer_activity_by_contact WHERE tenant_id=%s AND contact_id=%s",
        fetch_size=limit,
    )
    paging_state=None
    if activity_cursor and len(activity_cursor)>4096:
        raise HTTPException(400,"Invalid activity cursor")
    if activity_cursor:
        try:
            paging_state=base64.urlsafe_b64decode(activity_cursor.encode("ascii"))
        except (ValueError,binascii.Error,UnicodeEncodeError):
            raise HTTPException(400,"Invalid activity cursor")
    result=session.execute(statement,(tid,cid),paging_state=paging_state)
    activity=[_json_row(row) for row in result.current_rows]
    next_cursor=base64.urlsafe_b64encode(result.paging_state).decode("ascii") if result.paging_state else None
    return {
        "contact": _json_row(contact),
        "deals": deals,
        "tasks": tasks,
        "conversations": conversations,
        "activity": activity,
        "activity_next_cursor": next_cursor,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
