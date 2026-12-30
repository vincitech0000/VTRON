"""Tenant-bound Stalwart JMAP webmail API.

Mailbox credentials remain encrypted in a short-lived HttpOnly cookie. Every
API request also requires the VYTRON bearer token and a current tenant mailbox
mapping. The Stalwart management token is never used for end-user mail access.
"""
import base64, hmac, json, os, re, time
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import formatdate
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen
from uuid import UUID
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request as FastAPIRequest, Response, UploadFile
from pydantic import EmailStr, TypeAdapter, ValidationError
from starlette.responses import Response as RawResponse, StreamingResponse

from .auth import owner
from .stalwart_mail_admin import _tenant_id

router = APIRouter()
CORE, MAIL, SUBMISSION = "urn:ietf:params:jmap:core", "urn:ietf:params:jmap:mail", "urn:ietf:params:jmap:submission"
MAIL_COOKIE = "vytron_mail_session"
COOKIE = MAIL_COOKIE
SESSION_TTL = 1800
MAX_FILE = 10 * 1024 * 1024
MAX_FILES_TOTAL = 20 * 1024 * 1024
MAX_BODY = 200_000
MAILS_PER_PAGE = 100
EMAILS = TypeAdapter(list[EmailStr])
MIME_TYPE = re.compile(r"^[A-Za-z0-9!#$&^_.+-]+/[A-Za-z0-9!#$&^_.+-]+$")


class MailError(RuntimeError): pass
class MailAuthError(MailError): pass


class JmapClient:
    def __init__(self, base_url: str, email: str, password: str, opener=None):
        parsed = urlsplit((base_url or "").strip())
        if parsed.scheme != "https" or not parsed.netloc:
            raise MailError("Stalwart URL must use HTTPS")
        if not email or not password:
            raise MailAuthError("Mailbox email and password are required")
        self.base_url = base_url.rstrip("/")
        self.email, self.password = email, password
        self.auth = "Basic " + base64.b64encode((email + ":" + password).encode()).decode()
        self.opener = opener or urlopen
        self.account_id = None

    def request(self, url: str, method="GET", body=None, content_type=None, max_size=2*1024*1024):
        headers = {"Authorization": self.auth, "Accept": "application/json, application/octet-stream"}
        if content_type: headers["Content-Type"] = content_type
        try:
            with self.opener(Request(url, data=body, headers=headers, method=method), timeout=15) as response:
                data = response.read(max_size + 1)
        except HTTPError as exc:
            if exc.code == 401: raise MailAuthError("Stalwart rejected the mailbox credentials") from exc
            if exc.code == 403: raise MailError("Mailbox permission denied") from exc
            if exc.code == 429: raise MailError("Stalwart rate limit reached; retry shortly") from exc
            raise MailError(f"Stalwart mail request failed (HTTP {exc.code})") from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise MailError("Stalwart mail service is unavailable") from exc
        if len(data) > max_size: raise MailError("Stalwart response exceeded the permitted size")
        return data

    def authenticate(self):
        try: session = json.loads(self.request(self.base_url + "/jmap/session").decode())
        except (UnicodeDecodeError, ValueError) as exc: raise MailError("Invalid JMAP session response") from exc
        primary, accounts = session.get("primaryAccounts", {}), session.get("accounts", {})
        self.account_id = primary.get(MAIL) if isinstance(primary, dict) else None
        if not self.account_id or self.account_id not in accounts:
            raise MailError("Mailbox does not have JMAP mail access")
        return session

    def call(self, method: str, args: dict, submission=False):
        if not self.account_id: self.authenticate()
        using = [CORE, MAIL] + ([SUBMISSION] if submission else [])
        payload = json.dumps({"using": using, "methodCalls": [[method, {"accountId": self.account_id, **args}, "vtron"]]}).encode()
        raw = self.request(self.base_url + "/jmap/", "POST", payload, "application/json")
        try:
            rows = json.loads(raw.decode()).get("methodResponses", [])
            response = next(x for x in rows if len(x) == 3 and x[2] == "vtron")
            if response[0] == "error":
                kind = response[1].get("type", "error") if isinstance(response[1], dict) else "error"
                raise MailError(f"Stalwart rejected the mail operation ({kind})")
            if response[0] != method or not isinstance(response[1], dict): raise ValueError()
            return response[1]
        except MailError: raise
        except (ValueError, UnicodeDecodeError, StopIteration, TypeError, AttributeError) as exc:
            raise MailError("Invalid JMAP response") from exc

    def folders(self):
        return self.call("Mailbox/get", {"properties": ["id","name","role","parentId","totalEmails","unreadEmails"]}).get("list", [])

    def event_stream(self):
        stream = None
        try:
            session = self.authenticate()
            advertised = session.get("eventSourceUrl")
            if not isinstance(advertised, str) or not advertised:
                raise MailError("Stalwart did not advertise JMAP push notifications")
            event_url = (advertised.replace("{types}", "Email,Mailbox")
                         .replace("{closeafter}", "state")
                         .replace("{ping}", "45"))
            parsed = urlsplit(event_url)
            base = urlsplit(self.base_url)
            if parsed.scheme != "https" or parsed.netloc.casefold() != base.netloc.casefold():
                raise MailError("Stalwart advertised an untrusted event stream URL")
            req = Request(event_url, headers={
                "Authorization": self.auth,
                "Accept": "text/event-stream",
                "Cache-Control": "no-cache",
            })
            stream = self.opener(req, timeout=75)
            while True:
                line = stream.readline(64 * 1024 + 1)
                if not line:
                    break
                if len(line) > 64 * 1024:
                    yield b"event: sync-error\ndata: {}\n\n"
                    break
                yield line
        except MailAuthError:
            yield b"event: auth-error\ndata: {}\n\n"
        except HTTPError as exc:
            if exc.code == 401:
                yield b"event: auth-error\ndata: {}\n\n"
            else:
                yield b"event: sync-error\ndata: {}\n\n"
        except (URLError, TimeoutError, OSError):
            yield b"event: sync-error\ndata: {}\n\n"
        except MailError:
            yield b"event: sync-error\ndata: {}\n\n"
        finally:
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass

    def message(self, message_id):
        result = self.call("Email/get", {
            "ids": [message_id],
            "properties": ["id","mailboxIds","keywords","receivedAt","from","to","cc","subject","preview","hasAttachment","textBody","bodyValues","attachments"],
            "fetchTextBodyValues": True,
        }).get("list", [])
        if not result: raise MailError("Message not found")
        item = result[0]
        values = item.get("bodyValues", {})
        parts = [values.get(p.get("partId"), {}).get("value", "")
                 for p in item.get("textBody", []) if isinstance(values.get(p.get("partId")), dict)]
        item["bodyText"] = "\n".join(x for x in parts if isinstance(x, str))
        item.pop("bodyValues", None)
        return item

    def list_messages(self, folder_id, search="", limit=50):
        f = {"inMailbox": folder_id}
        if search.strip(): f = {"operator":"AND","conditions":[{"inMailbox":folder_id},{"text":search.strip()[:200]}]}
        result = self.call("Email/query", {"filter": f, "sort":[{"property":"receivedAt","isAscending":False}],
                                         "limit":max(1,min(limit,MAILS_PER_PAGE))})
        ids = result.get("ids", [])
        if not ids: return []
        fetched = self.call("Email/get", {"ids":ids,"properties":["id","mailboxIds","keywords","receivedAt","from","to","subject","preview","hasAttachment"]}).get("list", [])
        by_id = {x.get("id"):x for x in fetched}
        return [by_id[x] for x in ids if x in by_id]

    def update_keywords(self, message_id, seen=None, flagged=None):
        item = self.message(message_id)
        keywords = dict(item.get("keywords") or {})
        if seen is not None: keywords["$seen"] = seen
        if flagged is not None: keywords["$flagged"] = flagged
        result = self.call("Email/set", {"update":{message_id:{"keywords":keywords}}})
        if message_id not in result.get("updated", {}): raise MailError("Message update was not confirmed")
        return {"message_id":message_id,"keywords":keywords}

    def trash(self, message_id):
        item = self.message(message_id)
        folder = next((x for x in self.folders() if x.get("role") == "trash"), None)
        if not folder: raise MailError("Trash folder is unavailable")
        ids = {key:False for key in item.get("mailboxIds", {})}
        ids[folder["id"]] = True
        result = self.call("Email/set", {"update":{message_id:{"mailboxIds":ids}}})
        if message_id not in result.get("updated", {}): raise MailError("Move to Trash was not confirmed")
        return {"message_id":message_id,"moved_to_trash":True}

    def send(self, to, cc, bcc, subject, body, attachments):
        identities = self.call("Identity/get", {}).get("list", [])
        identity = next((x for x in identities if str(x.get("email","")).casefold() == self.email.casefold()), None)
        if not identity: raise MailError("No sending identity is configured for this mailbox")
        drafts = next((x for x in self.folders() if x.get("role") == "drafts"), None)
        if not drafts: raise MailError("Drafts folder is unavailable")
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = self.email, ", ".join(to), subject
        if cc: msg["Cc"] = ", ".join(cc)
        if bcc: msg["Bcc"] = ", ".join(bcc)
        msg["Date"] = formatdate(localtime=False, usegmt=True)
        msg.set_content(body)
        for name, mime, content in attachments:
            main, sub = mime.split("/", 1)
            msg.add_attachment(content, maintype=main, subtype=sub, filename=name)
        raw = msg.as_bytes()
        upload = self.request(f"{self.base_url}/jmap/upload/{quote(str(self.account_id),safe='')}/",
                              "POST", raw, "message/rfc822", max_size=256*1024)
        try: blob_id = json.loads(upload.decode())["blobId"]
        except (ValueError, KeyError, UnicodeDecodeError) as exc: raise MailError("Message upload was not confirmed") from exc
        imported = self.call("Email/import", {"emails":{"newDraft":{
            "blobId":blob_id,"mailboxIds":{drafts["id"]:True},"keywords":{"$draft":True}
        }}})
        draft = imported.get("created",{}).get("newDraft")
        if not isinstance(draft,dict) or not draft.get("id"): raise MailError("Draft creation failed")
        sent = next((x for x in self.folders() if x.get("role") == "sent"), None)
        submission = {"emailId":draft["id"],"identityId":identity["id"]}
        if sent:
            submission["onSuccessUpdateEmail"] = {
                "mailboxIds":{drafts["id"]:False,sent["id"]:True},"keywords":{"$draft":False}
            }
        created = self.call("EmailSubmission/set", {"create":{"newSubmission":submission}}, submission=True).get("created",{}).get("newSubmission")
        if not isinstance(created,dict) or not created.get("id"):
            raise MailError("Stalwart did not accept the mail submission")
        return {"submission_id":created["id"],"message_id":draft["id"],"status":"queued",
                "delivery_status":created.get("deliveryStatus",{})}

    def download(self, blob_id, filename, mime):
        url = f"{self.base_url}/jmap/download/{quote(str(self.account_id),safe='')}/{quote(blob_id,safe='')}/{quote(filename,safe='')}?type={quote(mime,safe='')}"
        return self.request(url, max_size=MAX_FILE)


def cipher():
    try: return Fernet(os.getenv("VYTRON_MAIL_SESSION_KEY","").encode("ascii"))
    except (ValueError, TypeError, UnicodeEncodeError):
        raise HTTPException(503, "Set VYTRON_MAIL_SESSION_KEY to a generated Fernet key")


def seal(value):
    return cipher().encrypt(json.dumps(value,separators=(",",":")).encode()).decode()


_seal = seal


def open_cookie(value):
    try: return json.loads(cipher().decrypt(value.encode(), ttl=SESSION_TTL).decode())
    except InvalidToken as exc: raise HTTPException(401,"Mailbox session expired; sign in again") from exc
    except (ValueError, UnicodeDecodeError, TypeError) as exc: raise HTTPException(401,"Invalid mailbox session") from exc


def cookie_options():
    return {"httponly":True,"secure":os.getenv("VYTRON_MAIL_COOKIE_SECURE","true").lower() in {"1","true","yes"},
            "samesite":"strict","path":"/v1/mail"}


def client_for(request, email, password):
    factory = getattr(request.app.state,"stalwart_mail_factory",None)
    if factory: return factory(email,password)
    url = os.getenv("STALWART_API_URL","").strip()
    if not url: raise HTTPException(503,"STALWART_API_URL is not configured")
    try: return JmapClient(url,email,password)
    except MailError as exc: raise HTTPException(503,str(exc)) from exc


def mailbox_row(session, tenant, email):
    claim = session.execute("SELECT tenant_id,mailbox_id,status FROM mailbox_claims_by_email WHERE email=%s",(email,)).one()
    if not claim or claim.tenant_id != tenant or claim.status != "active": return None
    return session.execute("SELECT email,domain_name,stalwart_account_id,status FROM mailboxes_by_tenant WHERE tenant_id=%s AND mailbox_id=%s",(tenant,claim.mailbox_id)).one()


def context(request, user):
    token = request.cookies.get(COOKIE)
    if not token: raise HTTPException(401,"Sign in to your mailbox")
    data = open_cookie(token)
    tenant = _tenant_id(user)
    if data.get("tenant_id") != str(tenant) or data.get("user_id") != str(UUID(user["user_id"])):
        raise HTTPException(403,"Mailbox session belongs to another VYTRON user")
    email = data.get("email")
    if not isinstance(email,str): raise HTTPException(401,"Invalid mailbox session")
    row = mailbox_row(request.app.state.cassandra_session,tenant,email)
    if not row or row.status != "active" or str(row.stalwart_account_id) != str(data.get("account_id")):
        raise HTTPException(403,"Mailbox is no longer active for this workspace")
    client = client_for(request,email,data.get("password",""))
    client.account_id = str(data["account_id"])
    return client,email


def _event_ticket_secret():
    secret = os.getenv("VYTRON_TOKEN_SECRET", "")
    if len(secret) < 32:
        raise HTTPException(503, "VYTRON_TOKEN_SECRET is not configured")
    return secret.encode("utf-8")


def _issue_event_ticket(tenant_id: str, user_id: str, email: str, account_id: str) -> str:
    payload = {
        "tenant_id": tenant_id,
        "user_id": user_id,
        "email": email,
        "account_id": account_id,
        "exp": int(time.time()) + 20 * 60,
    }
    raw = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).rstrip(b"=").decode()
    signature = base64.urlsafe_b64encode(
        hmac.new(_event_ticket_secret(), raw.encode(), "sha256").digest()
    ).rstrip(b"=").decode()
    return raw + "." + signature


def _verify_event_ticket(ticket: str) -> dict:
    try:
        raw, signature = ticket.split(".", 1)
        expected = base64.urlsafe_b64encode(
            hmac.new(_event_ticket_secret(), raw.encode(), "sha256").digest()
        ).rstrip(b"=").decode()
        if not hmac.compare_digest(signature, expected):
            raise ValueError()
        payload = json.loads(base64.urlsafe_b64decode(raw + "=" * ((4 - len(raw) % 4) % 4)))
        if not isinstance(payload, dict) or int(payload.get("exp", 0)) < int(time.time()):
            raise ValueError()
        return payload
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(401, "Mailbox event ticket is expired or invalid") from exc


def _mail_event_context(request: FastAPIRequest, ticket: str):
    claims = _verify_event_ticket(ticket)
    user = {"tenant_id": claims.get("tenant_id"), "user_id": claims.get("user_id"), "role": "owner"}
    client, email = context(request, user)
    if email != claims.get("email") or str(client.account_id) != str(claims.get("account_id")):
        raise HTTPException(403, "Mailbox event ticket does not match the active mailbox session")
    return client


@router.post("/mail/session")
def login_mailbox(body: dict, request: FastAPIRequest, response: Response, user=Depends(owner)):
    email = str(body.get("email","")).strip().casefold()
    password = body.get("password")
    if not email or not isinstance(password,str) or not password: raise HTTPException(422,"Mailbox email and password are required")
    tenant = _tenant_id(user)
    row = mailbox_row(request.app.state.cassandra_session,tenant,email)
    if not row or row.status != "active" or not row.stalwart_account_id: raise HTTPException(404,"Active mailbox not found in this workspace")
    client = client_for(request,email,password)
    try: client.authenticate()
    except MailAuthError as exc: raise HTTPException(401,str(exc)) from exc
    except MailError as exc: raise HTTPException(502,str(exc)) from exc
    if str(client.account_id) != str(row.stalwart_account_id): raise HTTPException(403,"Stalwart mailbox does not match this workspace mapping")
    token = seal({"tenant_id":str(tenant),"user_id":str(UUID(user["user_id"])),"email":email,
                  "password":password,"account_id":str(client.account_id)})
    response.set_cookie(COOKIE,token,max_age=SESSION_TTL,**cookie_options())
    return {"email":email,"status":"connected","expires_in":SESSION_TTL}


@router.delete("/mail/session")
def logout_mailbox(response: Response, user=Depends(owner)):
    response.delete_cookie(COOKIE,**cookie_options())
    return {"status":"signed_out"}


@router.get("/mail/session")
def get_mail_session(request: FastAPIRequest, user=Depends(owner)):
    _client,email = context(request,user)
    return {"email":email,"status":"connected","protocol":"JMAP"}


@router.post("/mail/events-ticket")
def create_mail_events_ticket(request: FastAPIRequest, user=Depends(owner)):
    client, email = context(request, user)
    return {
        "ticket": _issue_event_ticket(
            str(_tenant_id(user)), str(UUID(user["user_id"])), email, str(client.account_id)
        ),
        "expires_in": 20 * 60,
    }


@router.get("/mail/events")
def mail_events(request: FastAPIRequest, ticket: str = Query(min_length=20, max_length=4096)):
    client = _mail_event_context(request, ticket)
    return StreamingResponse(
        client.event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@router.get("/mail/folders")
def get_mail_folders(request: FastAPIRequest, user=Depends(owner)):
    client,_email = context(request,user)
    try: rows = client.folders()
    except MailError as exc: raise HTTPException(502,str(exc)) from exc
    return {"items":[{"id":x.get("id"),"name":x.get("name"),"role":x.get("role"),
                      "total_emails":x.get("totalEmails",0),"unread_emails":x.get("unreadEmails",0)} for x in rows]}


@router.get("/mail/messages")
def get_mail_messages(request: FastAPIRequest, mailbox_id: str, q: str = "", limit: int = 50, user=Depends(owner)):
    if not 1 <= limit <= MAILS_PER_PAGE: raise HTTPException(422,"Message limit must be 1-100")
    client,_email = context(request,user)
    try: rows = client.list_messages(mailbox_id,q,limit)
    except MailError as exc: raise HTTPException(502,str(exc)) from exc
    return {"items":[{"id":x.get("id"),"subject":x.get("subject") or "(no subject)",
        "from":x.get("from") or [],"to":x.get("to") or [],"preview":x.get("preview") or "",
        "received_at":x.get("receivedAt"),"is_read":bool((x.get("keywords") or {}).get("$seen")),
        "is_flagged":bool((x.get("keywords") or {}).get("$flagged")),
        "has_attachment":bool(x.get("hasAttachment"))} for x in rows]}


@router.get("/mail/messages/{message_id}")
def read_mail_message(message_id: str, request: FastAPIRequest, user=Depends(owner)):
    client,_email = context(request,user)
    try: item = client.message(message_id)
    except MailError as exc: raise HTTPException(502,str(exc)) from exc
    return {"id":item.get("id"),"subject":item.get("subject") or "(no subject)",
        "from":item.get("from") or [],"to":item.get("to") or [],"cc":item.get("cc") or [],
        "received_at":item.get("receivedAt"),"body_text":item.get("bodyText",""),
        "is_read":bool((item.get("keywords") or {}).get("$seen")),
        "is_flagged":bool((item.get("keywords") or {}).get("$flagged")),
        "attachments":[{"blob_id":x.get("blobId"),"name":x.get("name") or "attachment",
            "type":x.get("type") if isinstance(x.get("type"),str) else "application/octet-stream",
            "size":x.get("size",0)} for x in item.get("attachments",[])]}


@router.post("/mail/messages/{message_id}/read")
def mark_mail_read(message_id: str, request: FastAPIRequest, user=Depends(owner)):
    client,_email = context(request,user)
    try: return client.update_keywords(message_id,seen=True)
    except MailError as exc: raise HTTPException(502,str(exc)) from exc


@router.post("/mail/messages/{message_id}/unread")
def mark_mail_unread(message_id: str, request: FastAPIRequest, user=Depends(owner)):
    client,_email = context(request,user)
    try: return client.update_keywords(message_id,seen=False)
    except MailError as exc: raise HTTPException(502,str(exc)) from exc


@router.post("/mail/messages/{message_id}/flag")
def mark_mail_flag(message_id: str, request: FastAPIRequest, flagged: bool = True, user=Depends(owner)):
    client,_email = context(request,user)
    try: return client.update_keywords(message_id,flagged=flagged)
    except MailError as exc: raise HTTPException(502,str(exc)) from exc


@router.post("/mail/messages/{message_id}/trash")
def trash_mail_message(message_id: str, request: FastAPIRequest, user=Depends(owner)):
    client,_email = context(request,user)
    try: return client.trash(message_id)
    except MailError as exc: raise HTTPException(502,str(exc)) from exc


@router.post("/mail/send")
def send_mail(request: FastAPIRequest, to: str = Form(...), subject: str = Form(...),
              body: str = Form(...), cc: str = Form(""), bcc: str = Form(""),
              attachments: list[UploadFile] = File(default=[]), user=Depends(owner)):
    client,_email = context(request,user)
    if len(body)>MAX_BODY: raise HTTPException(413,"Message body exceeds the 200,000 character limit")
    if not subject.strip() or len(subject)>998: raise HTTPException(422,"A valid subject is required")
    try:
        to_list=[str(x) for x in EMAILS.validate_python([x.strip() for x in to.split(",") if x.strip()])]
        cc_list=[str(x) for x in EMAILS.validate_python([x.strip() for x in cc.split(",") if x.strip()])]
        bcc_list=[str(x) for x in EMAILS.validate_python([x.strip() for x in bcc.split(",") if x.strip()])]
    except ValidationError as exc: raise HTTPException(422,"One or more recipient addresses are invalid") from exc
    if not to_list and not cc_list and not bcc_list: raise HTTPException(422,"At least one recipient is required")
    files=[]; total=0
    for file in attachments:
        name=(file.filename or "attachment").replace("/","_").replace("\\","_")[:180]
        content=file.file.read(MAX_FILE+1)
        if len(content)>MAX_FILE: raise HTTPException(413,"An attachment exceeds 10 MiB")
        total += len(content)
        if total>MAX_FILES_TOTAL: raise HTTPException(413,"Attachments exceed 20 MiB total")
        mime=file.content_type if file.content_type and MIME_TYPE.fullmatch(file.content_type) else "application/octet-stream"
        files.append((name,mime,content))
    try: return client.send(to_list,cc_list,bcc_list,subject.strip(),body,files)
    except MailError as exc: raise HTTPException(502,str(exc)) from exc


@router.get("/mail/messages/{message_id}/attachments/{blob_id}")
def download_attachment(message_id: str, blob_id: str, request: FastAPIRequest, user=Depends(owner)):
    client,_email = context(request,user)
    try:
        item=client.message(message_id)
        match=next((x for x in item.get("attachments",[]) if str(x.get("blobId"))==blob_id),None)
        if not match: raise HTTPException(404,"Attachment not found on this message")
        name=(str(match.get("name") or "attachment").replace("/","_").replace("\\","_"))[:180]
        mime=match.get("type") if isinstance(match.get("type"),str) and MIME_TYPE.fullmatch(match.get("type")) else "application/octet-stream"
        payload=client.download(blob_id,name,mime)
    except HTTPException: raise
    except MailError as exc: raise HTTPException(502,str(exc)) from exc
    return RawResponse(payload,media_type=mime,headers={"Content-Disposition":"attachment; filename*=UTF-8''"+quote(name,safe="")})
