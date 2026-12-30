from datetime import datetime, timezone
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from .auth import current_user

router=APIRouter()
CHANNELS=("whatsapp","telegram","email","sms")


class ConsentInput(BaseModel):
    channel: str = Field(pattern="^(whatsapp|telegram|email|sms)$")
    status: str = Field(pattern="^(granted|denied|withdrawn|unknown)$")
    source: str = Field(default="manual",max_length=120)


def _contact(session,tenant_id,contact_id):
    return session.execute(
        "SELECT contact_id FROM contacts_by_tenant WHERE tenant_id=%s AND contact_id=%s",
        (tenant_id,contact_id),
    ).one()


@router.get("/contacts/{contact_id}/consent")
def list_contact_consent(contact_id:str,request:Request,user=Depends(current_user)):
    try: cid=UUID(contact_id)
    except ValueError: raise HTTPException(400,"Invalid contact id")
    session=request.app.state.cassandra_session
    tid=UUID(user["tenant_id"])
    if not _contact(session,tid,cid): raise HTTPException(404,"Contact not found")
    rows=session.execute(
        "SELECT channel,consent_status,source,captured_at,revoked_at,updated_at FROM contact_channel_consent_by_contact WHERE tenant_id=%s AND contact_id=%s",
        (tid,cid),
    )
    return {"items":[{key:(str(value) if isinstance(value,(UUID,datetime)) else value) for key,value in zip(row._fields,row)} for row in rows]}


@router.put("/contacts/{contact_id}/consent")
def set_contact_consent(contact_id:str,body:ConsentInput,request:Request,user=Depends(current_user)):
    try: cid=UUID(contact_id)
    except ValueError: raise HTTPException(400,"Invalid contact id")
    session=request.app.state.cassandra_session
    tid=UUID(user["tenant_id"])
    if not _contact(session,tid,cid): raise HTTPException(404,"Contact not found")
    now=datetime.now(timezone.utc)
    revoked=now if body.status in ("denied","withdrawn") else None
    session.execute(
        "INSERT INTO contact_channel_consent_by_contact (tenant_id,contact_id,channel,consent_status,source,captured_at,revoked_at,updated_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
        (tid,cid,body.channel,body.status,body.source,now if body.status=="granted" else None,revoked,now),
    )
    return {"contact_id":contact_id,"channel":body.channel,"status":body.status,"updated_at":now.isoformat()}
