import base64, hashlib, hmac, json, os, secrets, smtplib, ssl, time
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from uuid import uuid4, UUID
from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, EmailStr, Field

router = APIRouter()
def db(request): return request.app.state.cassandra_session
def _b64(data): return base64.urlsafe_b64encode(data).rstrip(b"=").decode()
def _token(payload):
    secret=os.getenv("VYTRON_TOKEN_SECRET","")
    if len(secret)<32: raise RuntimeError("Set VYTRON_TOKEN_SECRET to a random value of at least 32 characters")
    body=_b64(json.dumps(payload,separators=(",",":")).encode())
    return body+"."+_b64(hmac.new(secret.encode(),body.encode(),hashlib.sha256).digest())
def _decode(token):
    try:
        body,sig=token.split(".",1); secret=os.environ["VYTRON_TOKEN_SECRET"]
        expected=_b64(hmac.new(secret.encode(),body.encode(),hashlib.sha256).digest())
        if not hmac.compare_digest(sig,expected): raise ValueError()
        data=json.loads(base64.urlsafe_b64decode(body+"="*((4-len(body)%4)%4)))
        if data["exp"]<int(time.time()): raise ValueError()
        return data
    except Exception: raise HTTPException(401,"Invalid or expired bearer token")
ACCESS_TOKEN_SECONDS = 15 * 60
REFRESH_TOKEN_SECONDS = 30 * 24 * 60 * 60
ROLE_METHODS = {
    "owner": {"GET", "POST", "PUT", "PATCH", "DELETE"},
    "admin": {"GET", "POST", "PUT", "PATCH", "DELETE"},
    "manager": {"GET", "POST", "PUT", "PATCH", "DELETE"},
    "agent": {"GET", "POST", "PATCH"},
    "viewer": {"GET"},
}


def role_can_access(role: str, method: str, path: str) -> bool:
    """Route-aware RBAC: agents operate customer work, not admin/configuration surfaces."""
    method = method.upper()
    path = path.split("?", 1)[0]
    if path in {"/v1/auth/logout", "/v1/auth/password"} and method == "POST":
        return True
    if role in {"owner", "admin"}:
        return method in ROLE_METHODS[role] or method in {"HEAD", "OPTIONS"}
    if role == "viewer":
        return method in {"GET", "HEAD", "OPTIONS"}
    if role == "manager":
        if path.startswith(("/v1/team", "/v1/auth/bootstrap", "/v1/campaign-providers", "/v1/audit")):
            return False
        return method in ROLE_METHODS[role] or method in {"HEAD", "OPTIONS"}
    if role == "agent":
        read_only_admin = path.startswith((
            "/v1/team", "/v1/auth/bootstrap", "/v1/campaign-providers",
            "/v1/audit", "/v1/billing", "/v1/payments", "/v1/upi",
            "/v1/workflows", "/v1/campaigns", "/v1/segments",
            "/v1/analytics", "/v1/mailboxes",
        ))
        if read_only_admin and method != "GET":
            return False
        if method in {"GET", "HEAD", "OPTIONS"}:
            return True
        allowed = path.startswith((
            "/v1/inbox/conversations", "/v1/contacts", "/v1/deals",
            "/v1/tasks", "/v1/notifications",
        ))
        return allowed and method in {"POST", "PATCH"}
    return False


def current_user(request: Request, authorization: str|None=Header(default=None)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401,"Bearer token required")
    data = _decode(authorization[7:])
    try:
        tenant_id, user_id = UUID(data["tid"]), UUID(data["uid"])
    except (KeyError, ValueError, TypeError):
        raise HTTPException(401, "Invalid bearer identity")
    session = db(request)
    jti = data.get("jti")
    if jti and session.execute(
        "SELECT jti FROM auth_revoked_access_tokens_by_jti WHERE jti=%s", (str(jti),)
    ).one():
        raise HTTPException(401, "Access token has been revoked")
    member = session.execute(
        "SELECT role,status,email FROM users_by_tenant WHERE tenant_id=%s AND user_id=%s",
        (tenant_id,user_id),
    ).one()
    if not member or str(member.status or "").casefold() != "active":
        raise HTTPException(401, "Workspace membership is inactive")
    role = str(member.role or "").casefold()
    if role not in ROLE_METHODS:
        raise HTTPException(403, "Workspace role is not recognized")
    if not role_can_access(role, request.method, request.url.path):
        raise HTTPException(403, "Your workspace role cannot access this resource or action")
    return {
        "tenant_id": str(tenant_id), "user_id": str(user_id), "role": role,
        "email": str(member.email or data.get("email") or ""),
        "jti": str(jti) if jti else None, "expires_at": int(data["exp"]),
    }


def owner(user=Depends(current_user)):
    if user["role"]!="owner":
        raise HTTPException(403,"Owner role required")
    return user


def workspace_admin(user=Depends(current_user)):
    if user["role"] not in {"owner", "admin"}:
        raise HTTPException(403, "Workspace owner or admin role required")
    return user

class Bootstrap(BaseModel):
    tenant_name: str=Field(min_length=2,max_length=120)
    email: EmailStr
    display_name: str=Field(min_length=1,max_length=120)
    password: str=Field(min_length=12,max_length=200)
    bootstrap_key: str
class Signup(BaseModel):
    tenant_name: str=Field(min_length=2,max_length=120)
    email: EmailStr
    display_name: str=Field(min_length=1,max_length=120)
    password: str=Field(min_length=12,max_length=200)

class Login(BaseModel):
    email: EmailStr
    password: str
class OtpVerify(BaseModel):
    email: EmailStr
    challenge_id: str
    code: str=Field(min_length=6,max_length=6)
class PasswordChange(BaseModel):
    current_password: str
    new_password: str=Field(min_length=12,max_length=200)

def _hash(password, salt=None):
    salt=salt or secrets.token_bytes(16)
    return _b64(salt)+":"+_b64(hashlib.pbkdf2_hmac("sha256",password.encode(),salt,310000))
def _check(password, stored):
    try:
        salt, expected=stored.split(":")
        salt=base64.urlsafe_b64decode(salt+"="*((4-len(salt)%4)%4))
        return hmac.compare_digest(_hash(password,salt).split(":")[1],expected)
    except Exception: return False


def _validate_refresh_origin(request: Request):
    origin = (request.headers.get("origin") or "").rstrip("/")
    allowed = {
        value.strip().rstrip("/")
        for value in os.getenv(
            "VYTRON_CORS_ORIGINS",
            "http://localhost:3000,http://127.0.0.1:3000",
        ).split(",")
        if value.strip()
    }
    if not origin or origin not in allowed:
        raise HTTPException(403, "Refresh requests must originate from an approved VYTRON frontend")


def _remaining_session_ttl(expires_at, now=None):
    now = now or datetime.now(timezone.utc)
    if expires_at is None:
        return 0
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    remaining = int((expires_at - now).total_seconds())
    return max(0, min(REFRESH_TOKEN_SECONDS, remaining))


def _issue(user, session=None, response: Response | None = None):
    now = int(time.time())
    jti = str(uuid4())
    result = {
        "access_token": _token({
            "tid": str(user["tenant_id"]), "uid": str(user["user_id"]),
            "email": str(user["email"]), "role": str(user["role"]),
            "iat": now, "exp": now + ACCESS_TOKEN_SECONDS, "jti": jti,
        }),
        "token_type": "bearer",
        "expires_in": ACCESS_TOKEN_SECONDS,
        "refresh_expires_in": REFRESH_TOKEN_SECONDS,
    }
    if session is not None:
        refresh_token = secrets.token_urlsafe(48)
        token_hash = hashlib.sha256(refresh_token.encode("utf-8")).hexdigest()
        created = datetime.now(timezone.utc)
        tenant_id = UUID(str(user["tenant_id"]))
        user_id = UUID(str(user["user_id"]))
        expires_at = created + timedelta(seconds=REFRESH_TOKEN_SECONDS)
        session.execute(
            "INSERT INTO auth_refresh_sessions_by_token_hash "
            "(token_hash,tenant_id,user_id,created_at,expires_at,revoked_at) "
            "VALUES (%s,%s,%s,%s,%s,%s) USING TTL %s",
            (token_hash, tenant_id, user_id, created, expires_at, None, REFRESH_TOKEN_SECONDS),
        )
        session.execute(
            "INSERT INTO auth_refresh_sessions_by_user "
            "(tenant_id,user_id,created_at,token_hash,expires_at,revoked_at) "
            "VALUES (%s,%s,%s,%s,%s,%s) USING TTL %s",
            (tenant_id,user_id,created,token_hash,expires_at,None,REFRESH_TOKEN_SECONDS),
        )
        if response is not None:
            response.set_cookie(
                key="vytron_refresh",
                value=refresh_token,
                max_age=REFRESH_TOKEN_SECONDS,
                httponly=True,
                secure=os.getenv("VYTRON_MAIL_COOKIE_SECURE", "false").lower() in {"1", "true", "yes"},
                samesite="strict",
                path="/v1/auth",
            )
        else:
            result["refresh_token"] = refresh_token
    return result
def _send_otp(email, code):
    host=os.getenv("SMTP_HOST", "").strip()
    if not host: raise HTTPException(503,"Email delivery is not configured (SMTP_HOST)")
    try:
        port=int(os.getenv("SMTP_PORT","587"))
        timeout=min(max(int(os.getenv("SMTP_TIMEOUT","10")),3),30)
    except ValueError as exc:
        raise HTTPException(503,"SMTP port or timeout configuration is invalid") from exc
    if not 1 <= port <= 65535:
        raise HTTPException(503,"SMTP port is invalid")
    use_ssl=os.getenv("SMTP_USE_SSL","false").lower() in {"1","true","yes"}
    starttls=os.getenv("SMTP_STARTTLS","true").lower() in {"1","true","yes"}
    if use_ssl and starttls:
        raise HTTPException(503,"SMTP_USE_SSL and SMTP_STARTTLS cannot both be enabled")
    username=os.getenv("SMTP_USERNAME","")
    password=os.getenv("SMTP_PASSWORD","")
    if bool(username) != bool(password):
        raise HTTPException(503,"SMTP_USERNAME and SMTP_PASSWORD must be configured together")
    msg=EmailMessage()
    msg["Subject"]="Your VYTRON verification code"
    msg["From"]=os.getenv("SMTP_FROM","no-reply@localhost")
    msg["To"]=email
    msg.set_content(f"Your VYTRON verification code is {code}. It expires in 10 minutes. Do not share it.")
    factory=smtplib.SMTP_SSL if use_ssl else smtplib.SMTP
    kwargs={"timeout":timeout}
    if use_ssl:
        kwargs["context"]=ssl.create_default_context()
    with factory(host,port,**kwargs) as smtp:
        if starttls and not use_ssl:
            smtp.starttls(context=ssl.create_default_context())
        if username:
            smtp.login(username,password)
        smtp.send_message(msg)

@router.post("/auth/signup",status_code=202)
def signup(body: Signup, request: Request):
    email=str(body.email).lower()
    s=db(request)
    if s.execute("SELECT email FROM users_by_email WHERE email=%s",(email,)).one():
        raise HTTPException(409,"Email already registered")
    challenge_id,tid,uid=uuid4(),uuid4(),uuid4()
    code=f"{secrets.randbelow(1000000):06d}"
    payload=json.dumps({"tenant_name":body.tenant_name,"display_name":body.display_name,"password_hash":_hash(body.password),"tenant_id":str(tid),"user_id":str(uid)})
    now=datetime.now(timezone.utc)
    s.execute("INSERT INTO signup_challenges_by_email (email,challenge_id,code_hash,payload_json,expires_at,attempts,consumed,created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",(email,challenge_id,_hash(code),payload,now+timedelta(minutes=10),0,False,now))
    _send_otp(email,code)
    return {"challenge_id":str(challenge_id),"expires_in":600,"message":"Verify your email to finish creating your workspace"}

@router.post("/auth/signup/verify",status_code=201)
def verify_signup(body: OtpVerify, request: Request):
    email=str(body.email).lower()
    try: cid=UUID(body.challenge_id)
    except ValueError: raise HTTPException(400,"Invalid challenge id")
    s=db(request)
    row=s.execute("SELECT code_hash,payload_json,expires_at,attempts,consumed FROM signup_challenges_by_email WHERE email=%s AND challenge_id=%s",(email,cid)).one()
    if not row or row.consumed or row.expires_at.replace(tzinfo=timezone.utc)<datetime.now(timezone.utc) or row.attempts>=5:
        raise HTTPException(401,"OTP expired or unavailable")
    s.execute("UPDATE signup_challenges_by_email SET attempts=%s WHERE email=%s AND challenge_id=%s",(row.attempts+1,email,cid))
    if not _check(body.code,row.code_hash):
        raise HTTPException(401,"Incorrect OTP")
    payload=json.loads(row.payload_json); tid=UUID(payload["tenant_id"]); uid=UUID(payload["user_id"]); now=datetime.now(timezone.utc)
    if s.execute("SELECT email FROM users_by_email WHERE email=%s",(email,)).one():
        raise HTTPException(409,"Email already registered")
    s.execute("INSERT INTO tenants_by_id (tenant_id,name,status,created_at) VALUES (%s,%s,%s,%s)",(tid,payload["tenant_name"],"active",now))
    s.execute("INSERT INTO tenant_registry_by_shard (shard,tenant_id,created_at) VALUES (%s,%s,%s)",(tid.int % 16,tid,now))
    s.execute("INSERT INTO users_by_tenant (tenant_id,user_id,email,display_name,role,password_hash,status,created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",(tid,uid,email,payload["display_name"],"owner",payload["password_hash"],"active",now))
    s.execute("INSERT INTO users_by_email (email,tenant_id,user_id,status) VALUES (%s,%s,%s,%s)",(email,tid,uid,"active"))
    s.execute("UPDATE signup_challenges_by_email SET consumed=true WHERE email=%s AND challenge_id=%s",(email,cid))
    return {"tenant_id":str(tid),"user_id":str(uid),"email":email,"role":"owner","message":"Email verified. Workspace created; sign in to continue."}

@router.post("/auth/bootstrap",status_code=201)
def bootstrap(body: Bootstrap, request: Request):
    expected=os.getenv("VYTRON_BOOTSTRAP_KEY","")
    if not expected or not hmac.compare_digest(body.bootstrap_key,expected): raise HTTPException(403,"Invalid bootstrap key")
    s=db(request); email=str(body.email).lower()
    if s.execute("SELECT email FROM users_by_email WHERE email=%s",(email,)).one(): raise HTTPException(409,"Email already registered")
    tid,uid=uuid4(),uuid4(); now=datetime.now(timezone.utc)
    s.execute("INSERT INTO tenants_by_id (tenant_id,name,status,created_at) VALUES (%s,%s,%s,%s)",(tid,body.tenant_name,"active",now))
    s.execute("INSERT INTO tenant_registry_by_shard (shard,tenant_id,created_at) VALUES (%s,%s,%s)",(tid.int % 16,tid,now))
    s.execute("INSERT INTO users_by_tenant (tenant_id,user_id,email,display_name,role,password_hash,status,created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",(tid,uid,email,body.display_name,"owner",_hash(body.password),"active",now))
    s.execute("INSERT INTO users_by_email (email,tenant_id,user_id,status) VALUES (%s,%s,%s,%s)",(email,tid,uid,"active"))
    return {"tenant_id":str(tid),"user_id":str(uid),"email":email,"role":"owner","message":"Owner created; sign in to receive an email OTP."}

@router.post("/auth/login")
def login(body: Login, request: Request):
    email=str(body.email).lower(); row=db(request).execute("SELECT tenant_id,user_id,status FROM users_by_email WHERE email=%s",(email,)).one()
    if not row or row.status!="active": raise HTTPException(401,"Invalid credentials")
    user=db(request).execute("SELECT email,display_name,role,password_hash,status FROM users_by_tenant WHERE tenant_id=%s AND user_id=%s",(row.tenant_id,row.user_id)).one()
    if not user or user.status!="active" or not _check(body.password,user.password_hash): raise HTTPException(401,"Invalid credentials")
    challenge_id=uuid4(); code=f"{secrets.randbelow(1000000):06d}"
    db(request).execute("INSERT INTO otp_challenges_by_email (email,challenge_id,tenant_id,user_id,code_hash,expires_at,attempts,consumed) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",(email,challenge_id,row.tenant_id,row.user_id,_hash(code),datetime.now(timezone.utc)+timedelta(minutes=10),0,False))
    _send_otp(email,code)
    return {"challenge_id":str(challenge_id),"expires_in":600,"message":"Verification code sent"}

@router.post("/auth/verify-otp")
def verify_otp(body: OtpVerify, request: Request, response: Response):
    _validate_refresh_origin(request)
    email=str(body.email).lower()
    try: cid=UUID(body.challenge_id)
    except ValueError: raise HTTPException(400,"Invalid challenge id")
    s=db(request); row=s.execute("SELECT tenant_id,user_id,code_hash,expires_at,attempts,consumed FROM otp_challenges_by_email WHERE email=%s AND challenge_id=%s",(email,cid)).one()
    if not row or row.consumed or row.expires_at.replace(tzinfo=timezone.utc)<datetime.now(timezone.utc) or row.attempts>=5: raise HTTPException(401,"OTP expired or unavailable")
    s.execute("UPDATE otp_challenges_by_email SET attempts=%s WHERE email=%s AND challenge_id=%s",(row.attempts+1,email,cid))
    if not _check(body.code,row.code_hash): raise HTTPException(401,"Incorrect OTP")
    s.execute("UPDATE otp_challenges_by_email SET consumed=true WHERE email=%s AND challenge_id=%s",(email,cid))
    user=s.execute("SELECT role FROM users_by_tenant WHERE tenant_id=%s AND user_id=%s",(row.tenant_id,row.user_id)).one()
    return _issue({"tenant_id":row.tenant_id,"user_id":row.user_id,"email":email,"role":user.role}, s, response)

@router.get("/auth/me")
def me(user=Depends(current_user)): return user

@router.post("/auth/password")
def change_password(body: PasswordChange, request: Request, user=Depends(current_user)):
    s=db(request); row=s.execute("SELECT password_hash FROM users_by_tenant WHERE tenant_id=%s AND user_id=%s",(UUID(user["tenant_id"]),UUID(user["user_id"]))).one()
    if not row or not _check(body.current_password,row.password_hash): raise HTTPException(401,"Current password is incorrect")
    tenant_id, user_id = UUID(user["tenant_id"]), UUID(user["user_id"])
    s.execute("UPDATE users_by_tenant SET password_hash=%s WHERE tenant_id=%s AND user_id=%s",(_hash(body.new_password),tenant_id,user_id))
    now = datetime.now(timezone.utc)
    sessions = s.execute(
        "SELECT created_at,token_hash,expires_at FROM auth_refresh_sessions_by_user WHERE tenant_id=%s AND user_id=%s",
        (tenant_id,user_id),
    )
    for item in sessions:
        ttl = _remaining_session_ttl(item.expires_at,now)
        if ttl:
            s.execute(
                "UPDATE auth_refresh_sessions_by_token_hash USING TTL %s SET revoked_at=%s WHERE token_hash=%s IF revoked_at=null",
                (ttl,now,item.token_hash),
            )
            s.execute(
                "UPDATE auth_refresh_sessions_by_user USING TTL %s SET revoked_at=%s WHERE tenant_id=%s AND user_id=%s AND created_at=%s AND token_hash=%s",
                (ttl,now,tenant_id,user_id,item.created_at,item.token_hash),
            )
        else:
            s.execute("DELETE FROM auth_refresh_sessions_by_token_hash WHERE token_hash=%s",(item.token_hash,))
            s.execute(
                "DELETE FROM auth_refresh_sessions_by_user WHERE tenant_id=%s AND user_id=%s AND created_at=%s AND token_hash=%s",
                (tenant_id,user_id,item.created_at,item.token_hash),
            )
    return {"status":"updated","refresh_sessions_revoked":True}



class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=32, max_length=256)


@router.post("/auth/refresh")
def refresh_session(request: Request, response: Response, body: RefreshRequest | None = None):
    """Rotate a one-time opaque refresh token and issue a new short-lived access token."""
    _validate_refresh_origin(request)
    s = db(request)
    raw_refresh_token = request.cookies.get("vytron_refresh") or (body.refresh_token if body else "")
    if not raw_refresh_token:
        raise HTTPException(401, "Refresh token is required")
    token_hash = hashlib.sha256(raw_refresh_token.encode("utf-8")).hexdigest()
    row = s.execute(
        "SELECT tenant_id,user_id,created_at,expires_at,revoked_at FROM auth_refresh_sessions_by_token_hash "
        "WHERE token_hash=%s", (token_hash,),
    ).one()
    now = datetime.now(timezone.utc)
    if not row or row.revoked_at is not None:
        raise HTTPException(401, "Refresh token is invalid or already used")
    expiry = row.expires_at
    if expiry and expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=timezone.utc)
    if not expiry or expiry <= now:
        raise HTTPException(401, "Refresh token has expired")
    ttl = _remaining_session_ttl(expiry,now)
    if not ttl:
        raise HTTPException(401, "Refresh token has expired")
    rotated = s.execute(
        "UPDATE auth_refresh_sessions_by_token_hash USING TTL %s SET revoked_at=%s "
        "WHERE token_hash=%s IF revoked_at=null",
        (ttl,now,token_hash),
    ).one()
    if not bool(getattr(rotated, "applied", False)):
        raise HTTPException(401, "Refresh token has already been rotated")
    s.execute(
        "UPDATE auth_refresh_sessions_by_user USING TTL %s SET revoked_at=%s "
        "WHERE tenant_id=%s AND user_id=%s AND created_at=%s AND token_hash=%s",
        (ttl,now,row.tenant_id,row.user_id,row.created_at,token_hash),
    )
    member = s.execute(
        "SELECT email,role,status FROM users_by_tenant WHERE tenant_id=%s AND user_id=%s",
        (row.tenant_id, row.user_id),
    ).one()
    if not member or str(member.status or "").casefold() != "active":
        raise HTTPException(401, "Workspace membership is inactive")
    return _issue({
        "tenant_id": row.tenant_id, "user_id": row.user_id,
        "email": member.email, "role": member.role,
    }, s, response)


@router.post("/auth/logout")
def logout_session(request: Request, response: Response, user=Depends(current_user)):
    """Revoke the current access token and optionally the supplied refresh token."""
    _validate_refresh_origin(request)
    s = db(request)
    now = datetime.now(timezone.utc)
    if user.get("jti"):
        ttl = max(1, min(ACCESS_TOKEN_SECONDS, int(user["expires_at"] - time.time())))
        s.execute(
            "INSERT INTO auth_revoked_access_tokens_by_jti (jti,revoked_at) VALUES (%s,%s) USING TTL %s",
            (user["jti"], now, ttl),
        )
    tenant_id, user_id = UUID(user["tenant_id"]), UUID(user["user_id"])
    sessions = s.execute(
        "SELECT created_at,token_hash,expires_at FROM auth_refresh_sessions_by_user WHERE tenant_id=%s AND user_id=%s",
        (tenant_id,user_id),
    )
    revoked_count = 0
    for item in sessions:
        ttl = _remaining_session_ttl(item.expires_at,now)
        if ttl:
            result = s.execute(
                "UPDATE auth_refresh_sessions_by_token_hash USING TTL %s SET revoked_at=%s "
                "WHERE token_hash=%s IF revoked_at=null",
                (ttl,now,item.token_hash),
            ).one()
            if bool(getattr(result, "applied", False)):
                revoked_count += 1
            s.execute(
                "UPDATE auth_refresh_sessions_by_user USING TTL %s SET revoked_at=%s "
                "WHERE tenant_id=%s AND user_id=%s AND created_at=%s AND token_hash=%s",
                (ttl,now,tenant_id,user_id,item.created_at,item.token_hash),
            )
        else:
            s.execute("DELETE FROM auth_refresh_sessions_by_token_hash WHERE token_hash=%s",(item.token_hash,))
            s.execute(
                "DELETE FROM auth_refresh_sessions_by_user WHERE tenant_id=%s AND user_id=%s AND created_at=%s AND token_hash=%s",
                (tenant_id,user_id,item.created_at,item.token_hash),
            )
    response.delete_cookie(
        key="vytron_refresh",
        path="/v1/auth",
        secure=os.getenv("VYTRON_MAIL_COOKIE_SECURE", "false").lower() in {"1", "true", "yes"},
        httponly=True,
        samesite="strict",
    )
    return {"revoked": True, "refresh_sessions_revoked": revoked_count}
