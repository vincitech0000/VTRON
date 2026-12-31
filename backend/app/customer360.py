import base64
import binascii
import json
from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID, uuid4
from typing import Literal

from cassandra.query import BatchStatement
from pydantic import BaseModel, Field
from cassandra.query import SimpleStatement
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from .auth import current_user
from .resources import _audit, _customer_event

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



class BulkAssociationInput(BaseModel):
    resource_type: Literal["deals", "tasks"]
    resource_ids: list[UUID] = Field(min_length=1, max_length=100)
    contact_id: UUID | None = Field(...)


@router.post("/customer360/associations/bulk")
def bulk_associate_customer_records(
    body: BulkAssociationInput,
    request: Request,
    user=Depends(current_user),
):
    """Link or unlink up to 100 deals/tasks to a contact in the current tenant.

    Each canonical record update and its outbox event(s) share a logged
    Cassandra batch. The secondary projection is updated inline for a fast UI
    response and remains replayable from the outbox after an interrupted write.
    """
    ids = list(body.resource_ids)
    if len(set(ids)) != len(ids):
        raise HTTPException(422, "resource_ids must not contain duplicates")

    tenant_id = UUID(user["tenant_id"])
    actor_id = UUID(user["user_id"])
    session = request.app.state.cassandra_session
    contact_id = body.contact_id

    if contact_id is not None:
        contact = session.execute(
            "SELECT contact_id FROM contacts_by_tenant WHERE tenant_id=%s AND contact_id=%s",
            (tenant_id, contact_id),
        ).one()
        if contact is None:
            raise HTTPException(404, "Contact not found in this workspace")

    if body.resource_type == "deals":
        table, id_column, projection_table, projection_id = (
            "deals_by_tenant", "deal_id", "deals_by_contact", "deal_id"
        )
        selected_fields = ("title", "pipeline", "stage", "value", "currency", "status")
    else:
        table, id_column, projection_table, projection_id = (
            "tasks_by_tenant", "task_id", "tasks_by_contact", "task_id"
        )
        selected_fields = ("title", "assignee_id", "due_at", "priority", "status")

    # Validate the complete request before changing any row. All lookups are
    # primary-key reads scoped by tenant; there is no workspace-wide scan.
    records = []
    missing = []
    for resource_id in ids:
        row = session.execute(
            f"SELECT * FROM {table} WHERE tenant_id=%s AND {id_column}=%s",
            (tenant_id, resource_id),
        ).one()
        if row is None:
            missing.append(str(resource_id))
        else:
            records.append((resource_id, row))
    if missing:
        raise HTTPException(
            404,
            {"message": "One or more records were not found in this workspace", "missing_ids": missing},
        )

    updated = 0
    unchanged = 0
    changed_ids = []
    for resource_id, row in records:
        old_contact_id = getattr(row, "contact_id", None)
        if old_contact_id == contact_id:
            unchanged += 1
            continue

        now = datetime.now(timezone.utc)
        batch = BatchStatement()
        batch.add(
            f"UPDATE {table} SET contact_id=%s, updated_at=%s "
            f"WHERE tenant_id=%s AND {id_column}=%s",
            (contact_id, now, tenant_id, resource_id),
        )

        def append_outbox(target_contact_id, action, updated_at, payload):
            event_created_at = datetime.now(timezone.utc)
            batch.add(
                "INSERT INTO customer360_index_outbox_by_shard "
                "(shard,created_at,event_id,tenant_id,contact_id,resource_type,resource_id,action,updated_at,payload_json) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (
                    tenant_id.int % 16, event_created_at, uuid4(), tenant_id,
                    target_contact_id, body.resource_type, resource_id, action,
                    updated_at, json.dumps(payload or {}, default=str),
                ),
            )

        payload = {field: getattr(row, field, None) for field in selected_fields}
        if old_contact_id is not None:
            append_outbox(old_contact_id, "delete", getattr(row, "updated_at", None), {})
        if contact_id is not None:
            payload["contact_id"] = str(contact_id)
            append_outbox(contact_id, "upsert", now, payload)

        # Cassandra's logged batch keeps the canonical association update and
        # durable index events together if the API process stops mid-operation.
        session.execute(batch)

        if old_contact_id is not None:
            session.execute(
                f"DELETE FROM {projection_table} WHERE tenant_id=%s AND contact_id=%s "
                f"AND updated_at=%s AND {projection_id}=%s",
                (tenant_id, old_contact_id, getattr(row, "updated_at", None), resource_id),
            )
            _customer_event(
                session, tenant_id, old_contact_id, "unlinked",
                getattr(row, "title", body.resource_type.title()),
                body.resource_type[:-1].title() + " unlinked from contact",
                body.resource_type[:-1], resource_id, actor_id,
            )

        if contact_id is not None:
            if body.resource_type == "deals":
                session.execute(
                    "INSERT INTO deals_by_contact "
                    "(tenant_id,contact_id,updated_at,deal_id,title,pipeline,stage,value,currency,status) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (
                        tenant_id, contact_id, now, resource_id, getattr(row, "title", None),
                        getattr(row, "pipeline", None), getattr(row, "stage", None),
                        getattr(row, "value", None), getattr(row, "currency", None),
                        getattr(row, "status", None),
                    ),
                )
            else:
                session.execute(
                    "INSERT INTO tasks_by_contact "
                    "(tenant_id,contact_id,updated_at,task_id,title,assignee_id,due_at,priority,status) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (
                        tenant_id, contact_id, now, resource_id, getattr(row, "title", None),
                        getattr(row, "assignee_id", None), getattr(row, "due_at", None),
                        getattr(row, "priority", None), getattr(row, "status", None),
                    ),
                )
            _customer_event(
                session, tenant_id, contact_id, "linked",
                getattr(row, "title", body.resource_type.title()),
                body.resource_type[:-1].title() + " linked to contact",
                body.resource_type[:-1], resource_id, actor_id,
            )

        _audit(
            session, str(tenant_id), str(actor_id),
            "associate" if contact_id is not None else "dissociate",
            body.resource_type, str(resource_id),
        )
        updated += 1
        changed_ids.append(str(resource_id))

    return {
        "resource_type": body.resource_type,
        "contact_id": str(contact_id) if contact_id is not None else None,
        "requested": len(ids),
        "updated": updated,
        "unchanged": unchanged,
        "updated_ids": changed_ids,
    }
