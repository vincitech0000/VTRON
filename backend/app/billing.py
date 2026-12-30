import io
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from .auth import current_user, owner

router = APIRouter()
MAX_QR_BYTES = 2 * 1024 * 1024
MIME_MAGIC = {
    "image/png": b"\x89PNG\r\n\x1a\n",
    "image/jpeg": b"\xff\xd8\xff",
    "image/webp": b"RIFF",
}

def db(request): return request.app.state.cassandra_session
def tid(user): return UUID(user["tenant_id"])

class PaymentCreate(BaseModel):
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    currency: str = Field(default="INR", pattern="^INR$")
    description: str | None = Field(default=None, max_length=300)

class PaymentReference(BaseModel):
    utr: str = Field(min_length=6, max_length=80)
    payer_name: str = Field(min_length=1, max_length=120)

class PaymentDecision(BaseModel):
    decision: str = Field(pattern="^(verified|rejected)$")
    note: str | None = Field(default=None, max_length=500)

@router.put("/billing/upi/settings")
def save_upi_settings(request: Request, upi_id: str = Form(..., min_length=3, max_length=120),
                      payee_name: str = Form(..., min_length=1, max_length=120),
                      instructions: str = Form(default="", max_length=1000),
                      qr: UploadFile = File(...), user=Depends(owner)):
    content = qr.file.read(MAX_QR_BYTES + 1)
    if len(content) > MAX_QR_BYTES:
        raise HTTPException(413, "QR image must be 2 MB or smaller")
    mime = qr.content_type or ""
    if mime not in MIME_MAGIC or not content.startswith(MIME_MAGIC[mime]):
        raise HTTPException(415, "Upload a valid PNG, JPEG or WebP QR image")
    if mime == "image/webp" and content[8:12] != b"WEBP":
        raise HTTPException(415, "Invalid WebP image")
    now = datetime.now(timezone.utc)
    db(request).execute(
        "INSERT INTO upi_settings_by_tenant (tenant_id,upi_id,payee_name,instructions,qr_image,qr_mime,updated_at) VALUES (%s,%s,%s,%s,%s,%s,%s)",
        (tid(user), upi_id.strip(), payee_name.strip(), instructions.strip(), content, mime, now),
    )
    return {"status":"saved","upi_id":upi_id.strip(),"payee_name":payee_name.strip(),"updated_at":now.isoformat()}

@router.get("/billing/upi/settings")
def get_upi_settings(request: Request, user=Depends(current_user)):
    row=db(request).execute(
        "SELECT upi_id,payee_name,instructions,qr_mime,updated_at FROM upi_settings_by_tenant WHERE tenant_id=%s",
        (tid(user),),
    ).one()
    if not row: return {"configured":False}
    return {"configured":True,"upi_id":row.upi_id,"payee_name":row.payee_name,"instructions":row.instructions,"qr_url":"/v1/billing/upi/qr","updated_at":row.updated_at.isoformat()}

@router.get("/billing/upi/qr")
def get_upi_qr(request: Request, user=Depends(current_user)):
    row=db(request).execute("SELECT qr_image,qr_mime FROM upi_settings_by_tenant WHERE tenant_id=%s",(tid(user),)).one()
    if not row or not row.qr_image: raise HTTPException(404,"UPI QR has not been configured")
    return StreamingResponse(io.BytesIO(row.qr_image),media_type=row.qr_mime,headers={"Cache-Control":"private, no-store","X-Content-Type-Options":"nosniff"})

@router.delete("/billing/upi/settings")
def delete_upi_settings(request: Request, user=Depends(owner)):
    db(request).execute("DELETE FROM upi_settings_by_tenant WHERE tenant_id=%s",(tid(user),))
    return {"status":"deleted"}

@router.post("/billing/payments",status_code=201)
def create_payment(body: PaymentCreate, request: Request, user=Depends(current_user)):
    s=db(request); tenant_id=tid(user)
    if not s.execute("SELECT tenant_id FROM upi_settings_by_tenant WHERE tenant_id=%s",(tenant_id,)).one():
        raise HTTPException(409,"Workspace Owner has not configured UPI payments")
    pid=uuid4(); now=datetime.now(timezone.utc)
    s.execute("INSERT INTO payments_by_tenant (tenant_id,payment_id,amount,currency,description,status,utr,payer_name,review_note,created_by,created_at,updated_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
              (tenant_id,pid,body.amount,"INR",body.description,"awaiting_payment",None,None,None,UUID(user["user_id"]),now,now))
    return {"payment_id":str(pid),"status":"awaiting_payment","amount":str(body.amount),"currency":"INR","upi_qr_url":"/v1/billing/upi/qr"}

@router.post("/billing/payments/{payment_id}/submit-reference")
def submit_payment_reference(payment_id: str, body: PaymentReference, request: Request, user=Depends(current_user)):
    try: pid=UUID(payment_id)
    except ValueError: raise HTTPException(400,"Invalid payment id")
    s=db(request); tenant_id=tid(user)
    row=s.execute("SELECT status,created_by FROM payments_by_tenant WHERE tenant_id=%s AND payment_id=%s",(tenant_id,pid)).one()
    if not row: raise HTTPException(404,"Payment not found")
    if row.created_by != UUID(user["user_id"]) and user["role"] != "owner":
        raise HTTPException(403,"Only the payment creator or Owner can update this payment")
    if row.status not in ("awaiting_payment","rejected"):
        raise HTTPException(409,"Payment is not awaiting a reference")
    now=datetime.now(timezone.utc)
    s.execute("UPDATE payments_by_tenant SET utr=%s,payer_name=%s,status=%s,updated_at=%s WHERE tenant_id=%s AND payment_id=%s",
              (body.utr.strip(),body.payer_name.strip(),"submitted",now,tenant_id,pid))
    return {"payment_id":payment_id,"status":"submitted","message":"Reference submitted for Owner review"}

@router.get("/billing/payments")
def list_payments(request: Request, user=Depends(current_user)):
    rows=db(request).execute("SELECT payment_id,amount,currency,description,status,utr,payer_name,review_note,created_by,created_at,updated_at FROM payments_by_tenant WHERE tenant_id=%s LIMIT 200",(tid(user),))
    return {"items":[{"payment_id":str(r.payment_id),"amount":str(r.amount),"currency":r.currency,"description":r.description,"status":r.status,"utr":r.utr,"payer_name":r.payer_name,"review_note":r.review_note,"created_by":str(r.created_by),"created_at":r.created_at.isoformat(),"updated_at":r.updated_at.isoformat()} for r in rows]}

@router.post("/billing/payments/{payment_id}/review")
def review_payment(payment_id: str, body: PaymentDecision, request: Request, user=Depends(owner)):
    try: pid=UUID(payment_id)
    except ValueError: raise HTTPException(400,"Invalid payment id")
    s=db(request); tenant_id=tid(user)
    row=s.execute("SELECT status,utr FROM payments_by_tenant WHERE tenant_id=%s AND payment_id=%s",(tenant_id,pid)).one()
    if not row: raise HTTPException(404,"Payment not found")
    if row.status!="submitted" or not row.utr: raise HTTPException(409,"Payment has no submitted reference to review")
    now=datetime.now(timezone.utc)
    s.execute("UPDATE payments_by_tenant SET status=%s,review_note=%s,updated_at=%s WHERE tenant_id=%s AND payment_id=%s",(body.decision,body.note,now,tenant_id,pid))
    return {"payment_id":payment_id,"status":body.decision,"reviewed_at":now.isoformat()}
