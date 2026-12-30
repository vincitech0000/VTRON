import json
from uuid import UUID, uuid4
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from .auth import current_user

router = APIRouter()
MAX_SCAN = 10000
ALLOWED_FIELDS = {"status", "email", "phone", "tags"}
ALLOWED_OPS = {"eq", "neq", "contains", "exists"}


class Condition(BaseModel):
    field: str = Field(pattern="^(status|email|phone|tags)$")
    op: str = Field(pattern="^(eq|neq|contains|exists)$")
    value: str | bool


class SegmentDefinition(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    match: str = Field(default="all", pattern="^(all|any)$")
    conditions: list[Condition] = Field(min_length=1, max_length=20)


def _matches(contact, definition):
    checks = []
    for condition in definition.get("conditions", []):
        field, op, expected = condition["field"], condition["op"], condition["value"]
        actual = getattr(contact, field, None)
        if op == "exists":
            expected_exists = expected is True or str(expected).casefold() == "true"
            result = (actual is not None and actual != "") is expected_exists
        elif op == "contains" and field == "tags":
            result = expected in (actual or set())
        elif op == "eq":
            result = str(actual or "").casefold() == str(expected).casefold()
        elif op == "neq":
            result = str(actual or "").casefold() != str(expected).casefold()
        else:
            result = False
        checks.append(result)
    return all(checks) if definition.get("match", "all") == "all" else any(checks)


def resolve_segment(session, tenant_id, segment_id):
    try:
        sid = UUID(str(segment_id))
    except (ValueError, TypeError):
        raise HTTPException(422, "Invalid segment_id")
    row = session.execute(
        "SELECT segment_id,name,definition_json FROM segments_by_tenant WHERE tenant_id=%s AND segment_id=%s",
        (tenant_id, sid),
    ).one()
    if not row:
        raise HTTPException(404, "Audience segment not found")
    definition = json.loads(row.definition_json)
    contacts = session.execute(
        "SELECT contact_id,full_name,email,phone,status,tags FROM contacts_by_tenant WHERE tenant_id=%s LIMIT %s",
        (tenant_id, MAX_SCAN + 1),
    )
    matched = [c for c in contacts if _matches(c, definition)]
    if len(matched) > MAX_SCAN:
        raise HTTPException(422, "Segment exceeds the 10,000-contact preview limit; narrow the segment")
    return row, matched


@router.get("/segments")
def list_segments(request: Request, limit: int = Query(100, ge=1, le=200), user=Depends(current_user)):
    rows = request.app.state.cassandra_session.execute(
        "SELECT segment_id,name,definition_json,created_at,updated_at FROM segments_by_tenant WHERE tenant_id=%s LIMIT %s",
        (UUID(user["tenant_id"]), limit),
    )
    return {"items": [{
        "segment_id": str(r.segment_id), "name": r.name,
        "definition": json.loads(r.definition_json),
        "created_at": r.created_at.isoformat() if r.created_at else None,
        "updated_at": r.updated_at.isoformat() if r.updated_at else None,
    } for r in rows]}


@router.post("/segments", status_code=201)
def create_segment(body: SegmentDefinition, request: Request, user=Depends(current_user)):
    tid, sid = UUID(user["tenant_id"]), uuid4()
    now = datetime.now(timezone.utc)
    definition = body.model_dump()
    request.app.state.cassandra_session.execute(
        "INSERT INTO segments_by_tenant (tenant_id,segment_id,name,definition_json,created_at,updated_at) VALUES (%s,%s,%s,%s,%s,%s)",
        (tid, sid, body.name, json.dumps(definition), now, now),
    )
    return {"segment_id": str(sid), "name": body.name, "definition": definition, "created_at": now.isoformat()}


@router.get("/segments/{segment_id}/preview")
def preview_segment(segment_id: str, request: Request, limit: int = Query(100, ge=1, le=500), user=Depends(current_user)):
    row, contacts = resolve_segment(request.app.state.cassandra_session, UUID(user["tenant_id"]), segment_id)
    return {
        "segment_id": str(row.segment_id), "name": row.name,
        "total_matches": len(contacts),
        "items": [{"contact_id": str(c.contact_id), "name": c.full_name, "email": c.email, "phone": c.phone} for c in contacts[:limit]],
        "truncated": len(contacts) > limit,
        "notice": "Preview only. Campaign previews apply independent consent checks for the selected channel.",
    }
