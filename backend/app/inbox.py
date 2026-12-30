import re
from datetime import datetime, timezone
from uuid import UUID, uuid1, uuid4
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from .auth import current_user
from .telemetry import record_analytics_event
from .telemetry import record_customer_lifecycle_event
from .workflow_events import publish_workflow_trigger

router = APIRouter()
BUCKET_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")

def session(request):
    return request.app.state.cassandra_session

def tenant(user):
    return UUID(user["tenant_id"])

def _row(row):
    if row is None:
        return None
    out = {}
    for key in row._fields:
        value = getattr(row, key)
        if isinstance(value, (UUID, datetime)):
            value = str(value)
        out[key] = value
    return out

class ConversationCreate(BaseModel):
    channel: str = Field(pattern="^(whatsapp|telegram|email|sms|webchat)$")
    external_contact_id: str | None = Field(default=None, max_length=200)
    contact_id: str | None = None
    subject: str | None = Field(default=None, max_length=300)
    initial_message: str | None = Field(default=None, max_length=20000)

class ConversationUpdate(BaseModel):
    status: str | None = Field(default=None, pattern="^(open|pending|resolved|closed)$")
    priority: str | None = Field(default=None, pattern="^(low|normal|high|urgent)$")
    assignee_id: str | None = None
    subject: str | None = Field(default=None, max_length=300)
    contact_id: str | None = None

class MessageCreate(BaseModel):
    direction: str = Field(pattern="^(inbound|outbound|internal)$")
    content: str = Field(min_length=1, max_length=20000)
    message_type: str = Field(default="text", pattern="^(text|image|audio|video|file|location|system)$")
    provider_message_id: str | None = Field(default=None, max_length=300)
    metadata: dict = Field(default_factory=dict)

@router.get("/inbox/conversations")
def list_conversations(
    request: Request,
    bucket: str = Query(default_factory=lambda: datetime.now(timezone.utc).strftime("%Y-%m")),
    status: str | None = Query(default=None, pattern="^(open|pending|resolved|closed)$"),
    limit: int = Query(50, ge=1, le=200),
    user=Depends(current_user),
):
    if not BUCKET_RE.match(bucket):
        raise HTTPException(422, "bucket must use YYYY-MM format")
    s = session(request)
    tid = tenant(user)
    if status:
        rows = s.execute(
            "SELECT * FROM conversations_by_status WHERE tenant_id=%s AND status=%s AND inbox_bucket=%s LIMIT %s",
            (tid, status, bucket, limit),
        )
    else:
        rows = s.execute(
            "SELECT * FROM conversations_by_tenant WHERE tenant_id=%s AND inbox_bucket=%s LIMIT %s",
            (tid, bucket, limit),
        )
    return {"items": [_row(row) for row in rows], "bucket": bucket}

@router.post("/inbox/conversations", status_code=201)
def create_conversation(body: ConversationCreate, request: Request, user=Depends(current_user)):
    s = session(request)
    tid, cid = tenant(user), uuid4()
    now = datetime.now(timezone.utc)
    bucket = now.strftime("%Y-%m")
    status, priority = "open", "normal"
    contact_id = UUID(body.contact_id) if body.contact_id else None
    if contact_id:
        found = s.execute(
            "SELECT contact_id FROM contacts_by_tenant WHERE tenant_id=%s AND contact_id=%s",
            (tid, contact_id),
        ).one()
        if not found:
            raise HTTPException(404, "Contact not found in this workspace")
    common = (tid, bucket, now, cid, body.channel, status, priority, contact_id, body.external_contact_id, body.subject, None, now)
    s.execute(
        "INSERT INTO conversations_by_tenant (tenant_id,inbox_bucket,updated_at,conversation_id,channel,status,priority,contact_id,external_contact_id,subject,last_message_preview,created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        common,
    )
    s.execute(
        "INSERT INTO conversations_by_status (tenant_id,status,inbox_bucket,updated_at,conversation_id,channel,priority,contact_id,external_contact_id,subject,last_message_preview,created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (tid, status, bucket, now, cid, body.channel, priority, contact_id, body.external_contact_id, body.subject, None, now),
    )
    s.execute(
        "INSERT INTO conversations_by_id (tenant_id,conversation_id,inbox_bucket,updated_at,channel,status,priority,contact_id,external_contact_id,subject,last_message_preview,assignee_id,created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (tid, cid, bucket, now, body.channel, status, priority, contact_id, body.external_contact_id, body.subject, None, None, now),
    )
    if body.initial_message:
        mid = uuid1()
        s.execute(
            "INSERT INTO messages_by_conversation (tenant_id,conversation_id,message_id,direction,content,message_type,provider_message_id,delivery_status,metadata,created_at,actor_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (tid, cid, mid, "inbound", body.initial_message, "text", None, "received", "{}", now, None),
        )
        preview = body.initial_message[:500]
        s.execute(
            "DELETE FROM conversations_by_tenant WHERE tenant_id=%s AND inbox_bucket=%s AND updated_at=%s AND conversation_id=%s",
            (tid, bucket, now, cid),
        )
        s.execute(
            "INSERT INTO conversations_by_tenant (tenant_id,inbox_bucket,updated_at,conversation_id,channel,status,priority,contact_id,external_contact_id,subject,last_message_preview,created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (tid, bucket, now, cid, body.channel, status, priority, contact_id, body.external_contact_id, body.subject, preview, now),
        )
        s.execute(
            "UPDATE conversations_by_status SET last_message_preview=%s WHERE tenant_id=%s AND status=%s AND inbox_bucket=%s AND updated_at=%s AND conversation_id=%s",
            (preview, tid, status, bucket, now, cid),
        )
        s.execute(
            "UPDATE conversations_by_id SET last_message_preview=%s WHERE tenant_id=%s AND conversation_id=%s",
            (preview, tid, cid),
        )
    record_analytics_event(s,tid,"conversations_created","conversation.created","conversation",cid,now,UUID(user["user_id"]))
    if body.initial_message:
        record_analytics_event(s,tid,"inbound_messages","message.inbound","message",mid,now,None)
    if contact_id:
        preview = body.initial_message[:500] if body.initial_message else None
        s.execute("INSERT INTO conversations_by_contact (tenant_id,contact_id,updated_at,conversation_id,channel,status,priority,subject,last_message_preview) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)", (tid, contact_id, now, cid, body.channel, status, priority, body.subject, preview))
        s.execute("INSERT INTO customer_activity_by_contact (tenant_id,contact_id,event_id,occurred_at,event_type,title,description,resource_type,resource_id,actor_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)", (tid, contact_id, uuid1(), now, "conversation_created", body.subject or "New conversation", "Inbox conversation created", "conversation", cid, UUID(user["user_id"])))
        record_customer_lifecycle_event(
            s, tid, contact_id, "conversation_started", "conversation", cid, now,
        )
        if body.initial_message:
            record_customer_lifecycle_event(
                s, tid, contact_id, "message_received", "message", mid, now,
            )
    publish_workflow_trigger(request,tid,"conversation.created","conversation",cid,now,{"conversation_id":str(cid),"contact_id":str(contact_id) if contact_id else None,"channel":body.channel,"status":status},UUID(user["user_id"]))
    return {"conversation_id": str(cid), "status": status, "channel": body.channel, "inbox_bucket": bucket}

@router.get("/inbox/conversations/{conversation_id}")
def get_conversation(conversation_id: str, request: Request, user=Depends(current_user)):
    try:
        cid = UUID(conversation_id)
    except ValueError:
        raise HTTPException(400, "Invalid conversation id")
    rows = session(request).execute(
        "SELECT * FROM conversations_by_id WHERE tenant_id=%s AND conversation_id=%s",
        (tenant(user), cid),
    ).one()
    if not rows:
        raise HTTPException(404, "Conversation not found")
    return _row(rows)

@router.patch("/inbox/conversations/{conversation_id}")
def update_conversation(conversation_id: str, body: ConversationUpdate, request: Request, user=Depends(current_user)):
    try:
        cid = UUID(conversation_id)
    except ValueError:
        raise HTTPException(400, "Invalid conversation id")
    s, tid = session(request), tenant(user)
    current = s.execute(
        "SELECT inbox_bucket,updated_at,status,channel,priority,contact_id,external_contact_id,subject,last_message_preview,assignee_id,created_at FROM conversations_by_id WHERE tenant_id=%s AND conversation_id=%s",
        (tid, cid),
    ).one()
    if not current:
        raise HTTPException(404, "Conversation not found")
    data = body.model_dump(exclude_unset=True)
    if not data:
        raise HTTPException(422, "No update fields supplied")
    if "contact_id" in data:
        if data["contact_id"]:
            try:
                data["contact_id"] = UUID(data["contact_id"])
            except ValueError:
                raise HTTPException(422, "Invalid contact id")
            contact = s.execute(
                "SELECT contact_id FROM contacts_by_tenant WHERE tenant_id=%s AND contact_id=%s",
                (tid, data["contact_id"]),
            ).one()
            if not contact:
                raise HTTPException(404, "Contact not found in this workspace")
        else:
            data["contact_id"] = None
    if "assignee_id" in data and data["assignee_id"]:
        try:
            aid = UUID(data["assignee_id"])
        except ValueError:
            raise HTTPException(422, "Invalid assignee id")
        member = s.execute(
            "SELECT user_id FROM users_by_tenant WHERE tenant_id=%s AND user_id=%s",
            (tid, aid),
        ).one()
        if not member:
            raise HTTPException(422, "Assignee is not a member of this workspace")
        data["assignee_id"] = aid
    now = datetime.now(timezone.utc)
    bucket = current.inbox_bucket
    new_status = data.get("status", current.status)
    new_priority = data.get("priority", current.priority)
    new_subject = data.get("subject", current.subject)
    assignee = data.get("assignee_id", current.assignee_id)
    new_contact = data.get("contact_id", current.contact_id)
    s.execute(
        "UPDATE conversations_by_id SET status=%s,priority=%s,subject=%s,assignee_id=%s,contact_id=%s,updated_at=%s WHERE tenant_id=%s AND conversation_id=%s",
        (new_status, new_priority, new_subject, assignee, new_contact, now, tid, cid),
    )
    # The status-index row is a materialized query table; delete the old key and insert the new one.
    s.execute(
        "DELETE FROM conversations_by_status WHERE tenant_id=%s AND status=%s AND inbox_bucket=%s AND updated_at=%s AND conversation_id=%s",
        (tid, current.status, bucket, current.updated_at, cid),
    )
    s.execute(
        "DELETE FROM conversations_by_tenant WHERE tenant_id=%s AND inbox_bucket=%s AND updated_at=%s AND conversation_id=%s",
        (tid, bucket, current.updated_at, cid),
    )
    s.execute(
        "INSERT INTO conversations_by_tenant (tenant_id,inbox_bucket,updated_at,conversation_id,channel,status,priority,contact_id,external_contact_id,subject,last_message_preview,created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (tid, bucket, now, cid, current.channel, new_status, new_priority, new_contact, current.external_contact_id, new_subject, current.last_message_preview, current.created_at),
    )
    s.execute(
        "INSERT INTO conversations_by_status (tenant_id,status,inbox_bucket,updated_at,conversation_id,channel,priority,contact_id,external_contact_id,subject,last_message_preview,created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (tid, new_status, bucket, now, cid, current.channel, new_priority, new_contact, current.external_contact_id, new_subject, current.last_message_preview, current.created_at),
    )
    if current.contact_id:
        s.execute("DELETE FROM conversations_by_contact WHERE tenant_id=%s AND contact_id=%s AND updated_at=%s AND conversation_id=%s", (tid, current.contact_id, current.updated_at, cid))
    if new_contact:
        s.execute("INSERT INTO conversations_by_contact (tenant_id,contact_id,updated_at,conversation_id,channel,status,priority,subject,last_message_preview) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)", (tid, new_contact, now, cid, current.channel, new_status, new_priority, new_subject, current.last_message_preview))
        event_type = "conversation_linked" if new_contact != current.contact_id else "conversation_updated"
        description = "Conversation linked to this contact" if new_contact != current.contact_id else "Conversation status, priority, or assignment changed"
        s.execute("INSERT INTO customer_activity_by_contact (tenant_id,contact_id,event_id,occurred_at,event_type,title,description,resource_type,resource_id,actor_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)", (tid, new_contact, uuid1(), now, event_type, "Conversation updated", description, "conversation", cid, UUID(user["user_id"])))
    if new_status=="resolved" and current.status!="resolved":
        publish_workflow_trigger(request,tid,"conversation.resolved","conversation",cid,now,{"conversation_id":str(cid),"contact_id":str(new_contact) if new_contact else None,"channel":current.channel,"status":new_status},UUID(user["user_id"]))
    return {"conversation_id": conversation_id, "status": "updated"}

@router.get("/inbox/conversations/{conversation_id}/messages")
def list_messages(
    conversation_id: str,
    request: Request,
    limit: int = Query(100, ge=1, le=500),
    user=Depends(current_user),
):
    try:
        cid = UUID(conversation_id)
    except ValueError:
        raise HTTPException(400, "Invalid conversation id")
    s, tid = session(request), tenant(user)
    exists = s.execute(
        "SELECT conversation_id FROM conversations_by_id WHERE tenant_id=%s AND conversation_id=%s",
        (tid, cid),
    ).one()
    if not exists:
        raise HTTPException(404, "Conversation not found")
    rows = s.execute(
        "SELECT * FROM messages_by_conversation WHERE tenant_id=%s AND conversation_id=%s LIMIT %s",
        (tid, cid, limit),
    )
    return {"items": [_row(row) for row in rows]}

@router.post("/inbox/conversations/{conversation_id}/messages", status_code=201)
def add_message(conversation_id: str, body: MessageCreate, request: Request, user=Depends(current_user)):
    try:
        cid = UUID(conversation_id)
    except ValueError:
        raise HTTPException(400, "Invalid conversation id")
    s, tid = session(request), tenant(user)
    conversation = s.execute(
        "SELECT inbox_bucket,status,channel,updated_at,priority,contact_id,external_contact_id,subject,last_message_preview,created_at FROM conversations_by_id WHERE tenant_id=%s AND conversation_id=%s",
        (tid, cid),
    ).one()
    if not conversation:
        raise HTTPException(404, "Conversation not found")
    if conversation.status in ("resolved", "closed"):
        raise HTTPException(409, "Reopen the conversation before adding messages")
    now, mid = datetime.now(timezone.utc), uuid1()
    # Outbound records are intentionally marked not_dispatched until a provider adapter is configured.
    delivery = "received" if body.direction == "inbound" else ("internal" if body.direction == "internal" else "not_dispatched")
    actor = UUID(user["user_id"]) if body.direction == "internal" or body.direction == "outbound" else None
    import json
    s.execute(
        "INSERT INTO messages_by_conversation (tenant_id,conversation_id,message_id,direction,content,message_type,provider_message_id,delivery_status,metadata,created_at,actor_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (tid, cid, mid, body.direction, body.content, body.message_type, body.provider_message_id, delivery, json.dumps(body.metadata), now, actor),
    )
    if body.direction in ("inbound","outbound"):
        metric="inbound_messages" if body.direction=="inbound" else "outbound_messages"
        record_analytics_event(s,tid,metric,"message."+body.direction,"message",mid,now,actor)
    bucket = conversation.inbox_bucket
    preview = body.content[:500]
    s.execute(
        "UPDATE conversations_by_id SET last_message_preview=%s,updated_at=%s WHERE tenant_id=%s AND conversation_id=%s",
        (preview, now, tid, cid),
    )
    s.execute(
        "DELETE FROM conversations_by_tenant WHERE tenant_id=%s AND inbox_bucket=%s AND updated_at=%s AND conversation_id=%s",
        (tid, bucket, conversation.updated_at, cid),
    )
    s.execute(
        "INSERT INTO conversations_by_tenant (tenant_id,inbox_bucket,updated_at,conversation_id,channel,status,priority,contact_id,external_contact_id,subject,last_message_preview,created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (tid, bucket, now, cid, conversation.channel, conversation.status, conversation.priority, conversation.contact_id, conversation.external_contact_id, conversation.subject, preview, conversation.created_at),
    )
    s.execute(
        "DELETE FROM conversations_by_status WHERE tenant_id=%s AND status=%s AND inbox_bucket=%s AND updated_at=%s AND conversation_id=%s",
        (tid, conversation.status, bucket, conversation.updated_at, cid),
    )
    s.execute(
        "INSERT INTO conversations_by_status (tenant_id,status,inbox_bucket,updated_at,conversation_id,channel,priority,contact_id,external_contact_id,subject,last_message_preview,created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (tid, conversation.status, bucket, now, cid, conversation.channel, conversation.priority, conversation.contact_id, conversation.external_contact_id, conversation.subject, preview, conversation.created_at),
    )
    if conversation.contact_id:
        s.execute("DELETE FROM conversations_by_contact WHERE tenant_id=%s AND contact_id=%s AND updated_at=%s AND conversation_id=%s", (tid, conversation.contact_id, conversation.updated_at, cid))
        s.execute("INSERT INTO conversations_by_contact (tenant_id,contact_id,updated_at,conversation_id,channel,status,priority,subject,last_message_preview) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)", (tid, conversation.contact_id, now, cid, conversation.channel, conversation.status, conversation.priority, conversation.subject, preview))
        s.execute("INSERT INTO customer_activity_by_contact (tenant_id,contact_id,event_id,occurred_at,event_type,title,description,resource_type,resource_id,actor_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)", (tid, conversation.contact_id, uuid1(), now, "message_" + body.direction, "Conversation updated", body.content[:500], "conversation", cid, UUID(user["user_id"])))
        if body.direction == "inbound":
            record_customer_lifecycle_event(
                s, tid, conversation.contact_id, "message_received", "message", mid, now,
            )
    return {"message_id": str(mid), "conversation_id": conversation_id, "delivery_status": delivery}
