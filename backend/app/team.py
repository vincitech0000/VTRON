"""Tenant invitations and membership administration."""
import hashlib
import secrets
import smtplib
import ssl
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from uuid import NAMESPACE_URL, UUID, uuid5

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, EmailStr, Field
from .auth import current_user

router = APIRouter()
INVITATION_TTL_DAYS = 7
MEMBER_ROLES = {"admin", "manager", "agent", "viewer"}


def _tenant(user):
    return UUID(user["tenant_id"])


def _admin(user):
    if user["role"] not in {"owner", "admin"}:
        raise HTTPException(403, "Workspace owner or admin role required")


def _invitation_email(email, invite_url):
    host = ( __import__("os").getenv("SMTP_HOST") or "" ).strip()
    if not host:
        return False
    import os
    port = int(os.getenv("SMTP_PORT", "587"))
    timeout = min(max(int(os.getenv("SMTP_TIMEOUT", "10")), 3), 30)
    use_ssl = os.getenv("SMTP_USE_SSL", "false").lower() in {"1", "true", "yes"}
    starttls = os.getenv("SMTP_STARTTLS", "true").lower() in {"1", "true", "yes"}
    if use_ssl and starttls:
        raise RuntimeError("Conflicting SMTP TLS modes")
    username, password = os.getenv("SMTP_USERNAME", ""), os.getenv("SMTP_PASSWORD", "")
    if bool(username) != bool(password):
        raise RuntimeError("SMTP credentials must be configured together")
    message = EmailMessage()
    message["Subject"] = "You are invited to VYTRON"
    message["From"] = os.getenv("SMTP_FROM", "no-reply@localhost")
    message["To"] = email
    message.set_content(
        "You have been invited to join a VYTRON workspace.\n\n"
        "Open this secure invitation link to finish account setup:\n"
        + invite_url + "\n\nThe link expires in seven days and can be used once."
    )
    factory = smtplib.SMTP_SSL if use_ssl else smtplib.SMTP
    kwargs = {"timeout": timeout}
    if use_ssl:
        kwargs["context"] = ssl.create_default_context()
    with factory(host, port, **kwargs) as smtp:
        if starttls and not use_ssl:
            smtp.starttls(context=ssl.create_default_context())
        if username:
            smtp.login(username, password)
        smtp.send_message(message)
    return True


class InvitationInput(BaseModel):
    email: EmailStr
    role: str = Field(pattern="^(admin|manager|agent|viewer)$")


class InvitationAccept(BaseModel):
    token: str = Field(min_length=32, max_length=256)
    display_name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=12, max_length=200)


class RoleUpdate(BaseModel):
    role: str = Field(pattern="^(admin|manager|agent|viewer)$")


@router.get("/team/members")
def list_members(request: Request, user=Depends(current_user)):
    _admin(user)
    rows = request.app.state.cassandra_session.execute(
        "SELECT user_id,email,display_name,role,status,created_at "
        "FROM users_by_tenant WHERE tenant_id=%s LIMIT 500",
        (_tenant(user),),
    )
    return {"items": [{
        "user_id": str(row.user_id), "email": row.email,
        "display_name": row.display_name, "role": row.role,
        "status": row.status,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    } for row in rows]}


@router.get("/team/invitations")
def list_invitations(request: Request, user=Depends(current_user)):
    _admin(user)
    rows = request.app.state.cassandra_session.execute(
        "SELECT token_hash,email,role,status,created_at,expires_at,created_by "
        "FROM team_invitations_by_tenant WHERE tenant_id=%s LIMIT 200",
        (_tenant(user),),
    )
    return {"items": [{
        "invitation_id": row.token_hash, "email": row.email, "role": row.role,
        "status": row.status, "created_at": row.created_at.isoformat() if row.created_at else None,
        "expires_at": row.expires_at.isoformat() if row.expires_at else None,
        "created_by": str(row.created_by) if row.created_by else None,
    } for row in rows]}


@router.post("/team/invitations", status_code=201)
def create_invitation(body: InvitationInput, request: Request, user=Depends(current_user)):
    _admin(user)
    if body.role == "admin" and user["role"] != "owner":
        raise HTTPException(403, "Only the workspace owner can invite an administrator")
    email = str(body.email).strip().lower()
    session = request.app.state.cassandra_session
    existing = session.execute(
        "SELECT tenant_id,user_id,status FROM users_by_email WHERE email=%s", (email,)
    ).one()
    if existing:
        raise HTTPException(409, "This email is already registered")
    tenant_id = _tenant(user)
    raw_token = secrets.token_urlsafe(48)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(days=INVITATION_TTL_DAYS)
    session.execute(
        "INSERT INTO team_invitations_by_token_hash "
        "(token_hash,tenant_id,email,role,status,created_by,created_at,expires_at,accepted_by,accepted_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (token_hash,tenant_id,email,body.role,"pending",UUID(user["user_id"]),now,expires_at,None,None),
    )
    session.execute(
        "INSERT INTO team_invitations_by_tenant "
        "(tenant_id,created_at,token_hash,email,role,status,expires_at,created_by) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
        (tenant_id,now,token_hash,email,body.role,"pending",expires_at,UUID(user["user_id"])),
    )
    import os
    base = os.getenv("VYTRON_FRONTEND_URL", "http://localhost:3000").rstrip("/")
    invite_url = base + "/invite?token=" + raw_token
    delivery = "manual"
    try:
        delivery = "email" if _invitation_email(email, invite_url) else "manual"
    except Exception:
        delivery = "manual"
    result = {
        "email": email, "role": body.role, "status": "pending",
        "expires_at": expires_at.isoformat(), "delivery": delivery,
    }
    if delivery == "manual":
        result["invite_url"] = invite_url
        result["notice"] = "Copy this one-time invitation URL and send it securely. It is shown only once."
    else:
        result["notice"] = "Invitation email sent. The raw token is not returned."
    return result


@router.delete("/team/invitations/{invitation_id}")
def revoke_invitation(invitation_id: str, request: Request, user=Depends(current_user)):
    _admin(user)
    if len(invitation_id) != 64 or any(ch not in "0123456789abcdef" for ch in invitation_id.lower()):
        raise HTTPException(400, "Invalid invitation ID")
    session = request.app.state.cassandra_session
    row = session.execute(
        "SELECT status FROM team_invitations_by_token_hash WHERE token_hash=%s",
        (invitation_id,),
    ).one()
    if not row or row.status != "pending":
        raise HTTPException(404, "Pending invitation not found")
    session.execute(
        "UPDATE team_invitations_by_token_hash SET status=%s WHERE token_hash=%s IF status=%s",
        ("revoked",invitation_id,"pending"),
    )
    return {"invitation_id": invitation_id, "status": "revoked"}


@router.post("/team/invitations/accept", status_code=201)
def accept_invitation(body: InvitationAccept, request: Request):
    session = request.app.state.cassandra_session
    token_hash = hashlib.sha256(body.token.encode("utf-8")).hexdigest()
    invitation = session.execute(
        "SELECT tenant_id,email,role,status,expires_at,accepted_by "
        "FROM team_invitations_by_token_hash WHERE token_hash=%s",
        (token_hash,),
    ).one()
    now = datetime.now(timezone.utc)
    if not invitation or invitation.status not in {"pending", "accepted"}:
        raise HTTPException(404, "Invitation is invalid or has already been used")
    expires_at = invitation.expires_at
    if expires_at and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if not expires_at or expires_at <= now:
        raise HTTPException(410, "Invitation has expired")
    tenant_id = invitation.tenant_id
    user_id = uuid5(NAMESPACE_URL, "vytron-invitation:" + token_hash)
    email = str(invitation.email).lower()
    existing = session.execute(
        "SELECT tenant_id,user_id,status FROM users_by_email WHERE email=%s", (email,)
    ).one()
    if existing and (existing.tenant_id != tenant_id or existing.user_id != user_id):
        raise HTTPException(409, "This email is already registered")
    if not existing:
        from .auth import _hash
        session.execute(
            "INSERT INTO users_by_tenant (tenant_id,user_id,email,display_name,role,password_hash,status,created_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            (tenant_id,user_id,email,body.display_name,invitation.role,_hash(body.password),"pending_invitation",now),
        )
        session.execute(
            "INSERT INTO users_by_email (email,tenant_id,user_id,status) VALUES (%s,%s,%s,%s)",
            (email,tenant_id,user_id,"pending_invitation"),
        )
    elif existing.status not in {"pending_invitation", "active"}:
        raise HTTPException(409, "The existing account cannot accept this invitation")
    if invitation.status == "pending":
        claim = session.execute(
            "UPDATE team_invitations_by_token_hash SET status=%s,accepted_by=%s,accepted_at=%s "
            "WHERE token_hash=%s IF status=%s",
            ("accepted",user_id,now,token_hash,"pending"),
        ).one()
        if not bool(getattr(claim,"applied",False)):
            current = session.execute(
                "SELECT status,accepted_by FROM team_invitations_by_token_hash WHERE token_hash=%s",
                (token_hash,),
            ).one()
            if not current or current.status != "accepted" or current.accepted_by != user_id:
                raise HTTPException(409, "Invitation was accepted by another request")
    session.execute(
        "UPDATE users_by_tenant SET status=%s WHERE tenant_id=%s AND user_id=%s",
        ("active",tenant_id,user_id),
    )
    session.execute(
        "UPDATE users_by_email SET status=%s WHERE email=%s",
        ("active",email),
    )
    return {"tenant_id":str(tenant_id),"user_id":str(user_id),"email":email,
            "role":invitation.role,"status":"active","message":"Workspace invitation accepted. Sign in to continue."}


@router.patch("/team/members/{member_id}/role")
def update_member_role(member_id: str, body: RoleUpdate, request: Request, user=Depends(current_user)):
    _admin(user)
    try:
        target_id = UUID(member_id)
    except ValueError:
        raise HTTPException(400, "Invalid member ID")
    if target_id == UUID(user["user_id"]):
        raise HTTPException(409, "You cannot change your own workspace role")
    if body.role == "admin" and user["role"] != "owner":
        raise HTTPException(403, "Only the workspace owner can assign administrator role")
    session = request.app.state.cassandra_session
    tenant_id = _tenant(user)
    target = session.execute(
        "SELECT role,status FROM users_by_tenant WHERE tenant_id=%s AND user_id=%s",
        (tenant_id,target_id),
    ).one()
    if not target or target.status != "active":
        raise HTTPException(404, "Active workspace member not found")
    if target.role == "owner":
        raise HTTPException(409, "The workspace owner role cannot be reassigned")
    session.execute(
        "UPDATE users_by_tenant SET role=%s WHERE tenant_id=%s AND user_id=%s",
        (body.role,tenant_id,target_id),
    )
    return {"user_id":member_id,"role":body.role,"status":"updated"}


@router.delete("/team/members/{member_id}")
def deactivate_member(member_id: str, request: Request, user=Depends(current_user)):
    _admin(user)
    try:
        target_id = UUID(member_id)
    except ValueError:
        raise HTTPException(400, "Invalid member ID")
    if target_id == UUID(user["user_id"]):
        raise HTTPException(409, "You cannot deactivate your own account")
    session = request.app.state.cassandra_session
    tenant_id = _tenant(user)
    target = session.execute(
        "SELECT email,role,status FROM users_by_tenant WHERE tenant_id=%s AND user_id=%s",
        (tenant_id,target_id),
    ).one()
    if not target or target.status != "active":
        raise HTTPException(404, "Active workspace member not found")
    if target.role == "owner":
        raise HTTPException(409, "The workspace owner cannot be deactivated here")
    if user["role"] == "admin" and target.role == "admin":
        raise HTTPException(403, "An administrator cannot deactivate another administrator")
    session.execute(
        "UPDATE users_by_tenant SET status=%s WHERE tenant_id=%s AND user_id=%s",
        ("inactive",tenant_id,target_id),
    )
    session.execute(
        "UPDATE users_by_email SET status=%s WHERE email=%s",
        ("inactive",target.email),
    )
    now = datetime.now(timezone.utc)
    from .auth import _remaining_session_ttl
    refresh_rows = session.execute(
        "SELECT created_at,token_hash,expires_at FROM auth_refresh_sessions_by_user WHERE tenant_id=%s AND user_id=%s",
        (tenant_id,target_id),
    )
    for refresh in refresh_rows:
        ttl = _remaining_session_ttl(refresh.expires_at,now)
        if ttl:
            session.execute(
                "UPDATE auth_refresh_sessions_by_token_hash USING TTL %s SET revoked_at=%s WHERE token_hash=%s IF revoked_at=null",
                (ttl,now,refresh.token_hash),
            )
            session.execute(
                "UPDATE auth_refresh_sessions_by_user USING TTL %s SET revoked_at=%s WHERE tenant_id=%s AND user_id=%s AND created_at=%s AND token_hash=%s",
                (ttl,now,tenant_id,target_id,refresh.created_at,refresh.token_hash),
            )
        else:
            session.execute("DELETE FROM auth_refresh_sessions_by_token_hash WHERE token_hash=%s",(refresh.token_hash,))
            session.execute(
                "DELETE FROM auth_refresh_sessions_by_user WHERE tenant_id=%s AND user_id=%s AND created_at=%s AND token_hash=%s",
                (tenant_id,target_id,refresh.created_at,refresh.token_hash),
            )
    return {"user_id":member_id,"status":"inactive","refresh_sessions_revoked":True}
