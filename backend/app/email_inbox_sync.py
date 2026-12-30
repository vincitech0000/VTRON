"""Import Stalwart mailbox mail into VYTRON's shared email Inbox.

Each mailbox has a separate, read-only Stalwart API key. Its secret is stored
only as Fernet ciphertext in Cassandra; a singleton worker reads it, polls
JMAP Email/changes, and idempotently maps each JMAP Thread to one VYTRON
email-channel conversation.
"""
import json
import logging
import os
import time
from datetime import datetime, timezone
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request as UrlRequest, urlopen
from uuid import UUID, uuid1, uuid4

from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from .auth import current_user
from .stalwart_mail_admin import _tenant_id

log = logging.getLogger("vytron.email_inbox_sync")
router = APIRouter()
CORE = "urn:ietf:params:jmap:core"
MAIL = "urn:ietf:params:jmap:mail"
SYNC_SHARDS = 16
DEFAULT_PAGE_SIZE = 100
MAX_CHANGE_PAGES = 8
MAX_MESSAGE_TEXT = 20_000


class MailSyncError(RuntimeError):
    pass


class JmapReadClient:
    """Bearer-authenticated, read-only JMAP client for one mailbox API key."""

    def __init__(self, base_url: str, api_key: str, opener=None, timeout: int = 20):
        parsed = urlsplit((base_url or "").strip())
        if parsed.scheme != "https" or not parsed.netloc:
            raise MailSyncError("Stalwart URL must use HTTPS")
        if not api_key:
            raise MailSyncError("Mailbox sync API key is missing")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.opener = opener or urlopen
        self.timeout = min(max(int(timeout), 5), 45)
        self.account_id: str | None = None

    def _request(self, url: str, method="GET", body=None, content_type=None, max_size=4 * 1024 * 1024):
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/json",
        }
        if content_type:
            headers["Content-Type"] = content_type
        try:
            with self.opener(
                UrlRequest(url, data=body, headers=headers, method=method),
                timeout=self.timeout,
            ) as response:
                payload = response.read(max_size + 1)
        except HTTPError as exc:
            if exc.code == 401:
                raise MailSyncError("Stalwart mailbox sync key was rejected") from exc
            if exc.code == 403:
                raise MailSyncError("Stalwart mailbox sync key lacks read permissions") from exc
            if exc.code == 429:
                raise MailSyncError("Stalwart mail service rate limited mailbox synchronization") from exc
            raise MailSyncError(f"Stalwart mail sync request failed (HTTP {exc.code})") from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise MailSyncError("Stalwart mail service is temporarily unavailable") from exc
        if len(payload) > max_size:
            raise MailSyncError("Stalwart mail sync response exceeded the size limit")
        return payload

    def authenticate(self):
        try:
            data = json.loads(self._request(self.base_url + "/jmap/session").decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise MailSyncError("Stalwart returned an invalid JMAP session") from exc
        primary = data.get("primaryAccounts", {})
        accounts = data.get("accounts", {})
        account_id = primary.get(MAIL) if isinstance(primary, dict) else None
        if not account_id or not isinstance(accounts, dict) or account_id not in accounts:
            raise MailSyncError("Stalwart sync API key does not expose a JMAP mail account")
        self.account_id = str(account_id)
        return data

    def call(self, method: str, arguments: dict):
        if not self.account_id:
            self.authenticate()
        payload = json.dumps({
            "using": [CORE, MAIL],
            "methodCalls": [[method, {"accountId": self.account_id, **arguments}, "sync"]],
        }, separators=(",", ":")).encode("utf-8")
        raw = self._request(self.base_url + "/jmap/", "POST", payload, "application/json")
        try:
            envelope = json.loads(raw.decode("utf-8"))
            rows = envelope.get("methodResponses")
            item = next(row for row in rows if isinstance(row, list) and len(row) == 3 and row[2] == "sync")
            if item[0] == "error":
                details = item[1] if isinstance(item[1], dict) else {}
                error_type = str(details.get("type", "error"))
                if error_type == "cannotCalculateChanges":
                    raise MailSyncError("JMAP state expired; full mailbox resync required")
                raise MailSyncError(f"Stalwart rejected JMAP {method} ({error_type})")
            if item[0] != method or not isinstance(item[1], dict):
                raise ValueError()
            return item[1]
        except MailSyncError:
            raise
        except (UnicodeDecodeError, ValueError, TypeError, StopIteration, AttributeError) as exc:
            raise MailSyncError("Stalwart returned an invalid JMAP response") from exc

    def email_state(self):
        return self.call("Email/get", {"ids": [], "properties": ["id"]}).get("state")

    def folders(self):
        result = self.call("Mailbox/get", {
            "properties": ["id", "name", "role"],
        })
        return result.get("list", [])

    def query_folder(self, folder_id: str, limit: int = DEFAULT_PAGE_SIZE):
        result = self.call("Email/query", {
            "filter": {"inMailbox": folder_id},
            "sort": [{"property": "receivedAt", "isAscending": False}],
            "limit": max(1, min(limit, 200)),
        })
        return result.get("ids", [])

    def get_emails(self, ids: list[str]):
        if not ids:
            return []
        rows = self.call("Email/get", {
            "ids": ids,
            "properties": [
                "id", "threadId", "mailboxIds", "receivedAt", "sentAt",
                "from", "to", "cc", "subject", "preview", "textBody",
                "bodyValues", "hasAttachment", "attachments",
            ],
            "fetchTextBodyValues": True,
        })
        return rows.get("list", [])

    def changes(self, state: str, limit: int = 500):
        return self.call("Email/changes", {
            "sinceState": state,
            "maxChanges": max(1, min(limit, 1000)),
        })


def decrypt_mail_sync_key(ciphertext: str) -> str:
    key = os.getenv("VYTRON_MAIL_SYNC_KEY", "").strip().encode("ascii", errors="ignore")
    try:
        return Fernet(key).decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except (ValueError, TypeError):
        raise MailSyncError("VYTRON_MAIL_SYNC_KEY is missing or invalid")
    except InvalidToken as exc:
        raise MailSyncError("Mailbox sync credential could not be decrypted; re-enable shared Inbox sync") from exc


def _parse_timestamp(value, fallback=None):
    if isinstance(value, datetime):
        result = value
    elif isinstance(value, str):
        try:
            result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            result = fallback or datetime.now(timezone.utc)
    else:
        result = fallback or datetime.now(timezone.utc)
    if result.tzinfo is None:
        result = result.replace(tzinfo=timezone.utc)
    return result.astimezone(timezone.utc)


def _addresses(value):
    result = []
    for item in value or []:
        if isinstance(item, dict) and item.get("email"):
            result.append({
                "name": str(item.get("name") or "")[:200],
                "email": str(item["email"]).strip().casefold()[:320],
            })
    return result


def _body_text(item):
    values = item.get("bodyValues") or {}
    parts = []
    if isinstance(values, dict):
        for part in item.get("textBody") or []:
            if not isinstance(part, dict):
                continue
            value = values.get(part.get("partId"), {})
            if isinstance(value, dict) and isinstance(value.get("value"), str):
                parts.append(value["value"])
    return "\n".join(parts).strip()


def _external_address(direction, sender, recipients, mailbox_email):
    candidates = sender if direction == "inbound" else recipients
    for item in candidates:
        address = str(item.get("email") or "").casefold()
        if address and address != mailbox_email.casefold():
            return address
    return None


def _create_conversation(session, tenant_id, mailbox_id, thread_id, item, email, direction, received_at, preview):
    subject = str(item.get("subject") or "(no subject)")[:300]
    sender = _addresses(item.get("from"))
    recipients = _addresses(item.get("to"))
    external = _external_address(direction, sender, recipients, email)
    bucket = received_at.strftime("%Y-%m")
    now = received_at
    proposed = uuid4()
    session.execute(
        "INSERT INTO mail_thread_conversations_by_mailbox "
        "(tenant_id,mailbox_id,thread_id,conversation_id,inbox_bucket,subject,external_contact_id,created_at,updated_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
        (tenant_id, mailbox_id, thread_id, proposed, bucket, subject, external, now, now),
    )
    mapping = session.execute(
        "SELECT conversation_id,inbox_bucket,subject,external_contact_id,created_at "
        "FROM mail_thread_conversations_by_mailbox WHERE tenant_id=%s AND mailbox_id=%s AND thread_id=%s",
        (tenant_id, mailbox_id, thread_id),
    ).one()
    if not mapping:
        raise MailSyncError("Could not reserve the email thread mapping")
    conversation_id = mapping.conversation_id
    current = session.execute(
        "SELECT conversation_id FROM conversations_by_id WHERE tenant_id=%s AND conversation_id=%s",
        (tenant_id, conversation_id),
    ).one()
    if not current:
        status, priority = "open", "normal"
        session.execute(
            "INSERT INTO conversations_by_tenant "
            "(tenant_id,inbox_bucket,updated_at,conversation_id,channel,status,priority,contact_id,external_contact_id,subject,last_message_preview,created_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (tenant_id,bucket,now,conversation_id,"email",status,priority,None,
             mapping.external_contact_id, mapping.subject, preview[:500], mapping.created_at),
        )
        session.execute(
            "INSERT INTO conversations_by_status "
            "(tenant_id,status,inbox_bucket,updated_at,conversation_id,channel,priority,contact_id,external_contact_id,subject,last_message_preview,created_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (tenant_id,status,bucket,now,conversation_id,"email",priority,None,
             mapping.external_contact_id,mapping.subject,preview[:500],mapping.created_at),
        )
        session.execute(
            "INSERT INTO conversations_by_id "
            "(tenant_id,conversation_id,inbox_bucket,updated_at,channel,status,priority,contact_id,external_contact_id,subject,last_message_preview,assignee_id,created_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (tenant_id,conversation_id,bucket,now,"email",status,priority,None,
             mapping.external_contact_id,mapping.subject,preview[:500],None,mapping.created_at),
        )
    return conversation_id


def _bump_conversation(session, tenant_id, conversation_id, preview, occurred_at, inbound):
    current = session.execute(
        "SELECT inbox_bucket,updated_at,status,priority,contact_id,external_contact_id,subject,last_message_preview,created_at,channel "
        "FROM conversations_by_id WHERE tenant_id=%s AND conversation_id=%s",
        (tenant_id, conversation_id),
    ).one()
    if not current:
        raise MailSyncError("Email thread conversation disappeared during synchronization")
    bucket = current.inbox_bucket
    new_status = "open" if inbound and current.status in ("resolved", "closed") else current.status
    session.execute(
        "UPDATE conversations_by_id SET last_message_preview=%s,updated_at=%s,status=%s "
        "WHERE tenant_id=%s AND conversation_id=%s",
        (preview[:500], occurred_at, new_status, tenant_id, conversation_id),
    )
    session.execute(
        "DELETE FROM conversations_by_tenant WHERE tenant_id=%s AND inbox_bucket=%s AND updated_at=%s AND conversation_id=%s",
        (tenant_id,bucket,current.updated_at,conversation_id),
    )
    session.execute(
        "INSERT INTO conversations_by_tenant "
        "(tenant_id,inbox_bucket,updated_at,conversation_id,channel,status,priority,contact_id,external_contact_id,subject,last_message_preview,created_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (tenant_id,bucket,occurred_at,conversation_id,"email",new_status,current.priority,
         current.contact_id,current.external_contact_id,current.subject,preview[:500],current.created_at),
    )
    session.execute(
        "DELETE FROM conversations_by_status WHERE tenant_id=%s AND status=%s AND inbox_bucket=%s AND updated_at=%s AND conversation_id=%s",
        (tenant_id,current.status,bucket,current.updated_at,conversation_id),
    )
    session.execute(
        "INSERT INTO conversations_by_status "
        "(tenant_id,status,inbox_bucket,updated_at,conversation_id,channel,priority,contact_id,external_contact_id,subject,last_message_preview,created_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (tenant_id,new_status,bucket,occurred_at,conversation_id,"email",current.priority,
         current.contact_id,current.external_contact_id,current.subject,preview[:500],current.created_at),
    )


def import_jmap_email(session, tenant_id: UUID, mailbox_id: UUID, mailbox_email: str, item: dict):
    email_id = str(item.get("id") or "")
    thread_id = str(item.get("threadId") or email_id)
    if not email_id:
        raise MailSyncError("Stalwart email did not include an ID")
    received_at = _parse_timestamp(item.get("receivedAt") or item.get("sentAt"))
    sender, recipients = _addresses(item.get("from")), _addresses(item.get("to"))
    from_owner = any(x["email"] == mailbox_email.casefold() for x in sender)
    direction = "outbound" if from_owner else "inbound"
    body = _body_text(item)
    preview = str(item.get("preview") or body[:500] or "(Email message)")[:MAX_MESSAGE_TEXT]
    content = (body or preview)[:MAX_MESSAGE_TEXT]
    conversation_id = _create_conversation(
        session, tenant_id, mailbox_id, thread_id, item, mailbox_email,
        direction, received_at, preview,
    )
    proposed_message_id = uuid1()
    session.execute(
        "INSERT INTO mail_messages_by_mailbox "
        "(tenant_id,mailbox_id,jmap_email_id,thread_id,conversation_id,message_id,direction,received_at,synced_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
        (tenant_id,mailbox_id,email_id,thread_id,conversation_id,proposed_message_id,direction,received_at,datetime.now(timezone.utc)),
    )
    mapping = session.execute(
        "SELECT conversation_id,message_id,direction FROM mail_messages_by_mailbox "
        "WHERE tenant_id=%s AND mailbox_id=%s AND jmap_email_id=%s",
        (tenant_id,mailbox_id,email_id),
    ).one()
    if not mapping:
        raise MailSyncError("Could not reserve the imported email message")
    conversation_id = mapping.conversation_id
    exists = session.execute(
        "SELECT message_id FROM messages_by_conversation WHERE tenant_id=%s AND conversation_id=%s AND message_id=%s",
        (tenant_id,conversation_id,mapping.message_id),
    ).one()
    inserted = False
    if not exists:
        metadata = {
            "source": "stalwart",
            "mailbox_email": mailbox_email,
            "stalwart_email_id": email_id,
            "stalwart_thread_id": thread_id,
            "from": sender,
            "to": recipients,
            "cc": _addresses(item.get("cc")),
            "has_attachment": bool(item.get("hasAttachment")),
            "attachments": [
                {"name": str(x.get("name") or "attachment")[:180],
                 "type": str(x.get("type") or "application/octet-stream")[:120],
                 "size": int(x.get("size") or 0)}
                for x in (item.get("attachments") or []) if isinstance(x, dict)
            ],
        }
        message_direction = str(mapping.direction)
        session.execute(
            "INSERT INTO messages_by_conversation "
            "(tenant_id,conversation_id,message_id,direction,content,message_type,provider_message_id,delivery_status,metadata,created_at,actor_id) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (tenant_id,conversation_id,mapping.message_id,message_direction,content,"text",
             email_id,"received" if message_direction == "inbound" else "sent",
             json.dumps(metadata,separators=(",",":")),received_at,None),
        )
        inserted = True
    if inserted:
        _bump_conversation(session,tenant_id,conversation_id,preview,datetime.now(timezone.utc),mapping.direction == "inbound")
    return {"conversation_id": str(conversation_id), "message_id": str(mapping.message_id), "inserted": inserted}


def sync_mailbox_once(session, tenant_id: UUID, mailbox_id: UUID, email: str,
                      account_id: str, api_key: str, now=None, client_factory=None):
    now = now or datetime.now(timezone.utc)
    factory = client_factory or JmapReadClient
    client = factory(os.getenv("STALWART_API_URL", ""), api_key)
    client.authenticate()
    credential = session.execute(
        "SELECT email_state,enabled FROM mailbox_sync_credentials_by_mailbox "
        "WHERE tenant_id=%s AND mailbox_id=%s",
        (tenant_id,mailbox_id),
    ).one()
    if not credential or not credential.enabled:
        return {"processed":0,"state":"disabled"}
    if str(client.account_id) != str(account_id):
        raise MailSyncError("Stalwart API key resolved to the wrong mailbox account")
    folders = client.folders()
    inbox_ids = [str(x["id"]) for x in folders if x.get("role") == "inbox" and x.get("id")]
    sent_ids = [str(x["id"]) for x in folders if x.get("role") == "sent" and x.get("id")]
    target_folders = list(dict.fromkeys(inbox_ids + sent_ids))
    if not target_folders:
        raise MailSyncError("Stalwart mailbox has no Inbox or Sent folder")
    state = credential.email_state
    processed = 0

    def process_ids(ids):
        nonlocal processed
        unique_ids = list(dict.fromkeys(str(x) for x in ids if x))
        for item in client.get_emails(unique_ids):
            mailbox_ids = item.get("mailboxIds") or {}
            if not any(folder_id in mailbox_ids and mailbox_ids.get(folder_id) for folder_id in target_folders):
                continue
            imported = import_jmap_email(session,tenant_id,mailbox_id,email,item)
            if imported["inserted"]:
                processed += 1

    if not state:
        initial_state = client.email_state()
        ids = []
        for folder_id in target_folders:
            ids.extend(client.query_folder(folder_id, DEFAULT_PAGE_SIZE))
        process_ids(ids)
        state = initial_state
    # Reconcile all changes made while the initial query (or prior worker run) was in flight.
    for _page in range(MAX_CHANGE_PAGES):
        if not state:
            break
        try:
            changes = client.changes(state, 500)
        except MailSyncError as exc:
            if "state expired" not in str(exc).lower():
                raise
            state = client.email_state()
            ids = []
            for folder_id in target_folders:
                ids.extend(client.query_folder(folder_id, DEFAULT_PAGE_SIZE))
            process_ids(ids)
            continue
        changed_ids = list(changes.get("created") or []) + list(changes.get("updated") or [])
        process_ids(changed_ids)
        next_state = changes.get("newState")
        if not next_state:
            raise MailSyncError("Stalwart Email/changes response did not include newState")
        state = str(next_state)
        if not changes.get("hasMoreChanges"):
            break
    session.execute(
        "UPDATE mailbox_sync_credentials_by_mailbox SET email_state=%s,last_sync_at=%s,updated_at=%s "
        "WHERE tenant_id=%s AND mailbox_id=%s",
        (state,now,now,tenant_id,mailbox_id),
    )
    return {"processed":processed,"state":"synced","email_state":state}


def sync_registered_mailboxes_once(session, shard_count=SYNC_SHARDS, limit=200):
    totals = {"mailboxes":0,"processed_messages":0,"errors":0}
    for shard in range(shard_count):
        rows = session.execute(
            "SELECT tenant_id,mailbox_id,email,stalwart_account_id,enabled "
            "FROM mailbox_sync_registry_by_shard WHERE shard=%s LIMIT %s",
            (shard,limit),
        )
        for registry in rows:
            if not registry.enabled:
                continue
            totals["mailboxes"] += 1
            try:
                credentials = session.execute(
                    "SELECT api_key_cipher,email_state,enabled FROM mailbox_sync_credentials_by_mailbox "
                    "WHERE tenant_id=%s AND mailbox_id=%s",
                    (registry.tenant_id,registry.mailbox_id),
                ).one()
                if not credentials or not credentials.enabled:
                    continue
                key = decrypt_mail_sync_key(credentials.api_key_cipher)
                result = sync_mailbox_once(
                    session,registry.tenant_id,registry.mailbox_id,registry.email,
                    registry.stalwart_account_id,key,
                )
                totals["processed_messages"] += result["processed"]
            except Exception:
                totals["errors"] += 1
                log.exception("Email inbox synchronization failed for mailbox %s", registry.mailbox_id)
    return totals


@router.post("/inbox/email/sync")
def sync_current_tenant_email(request: Request, user=Depends(current_user)):
    session = request.app.state.cassandra_session
    tenant_id = _tenant_id(user)
    rows = session.execute(
        "SELECT mailbox_id,email,stalwart_account_id,status FROM mailboxes_by_tenant WHERE tenant_id=%s LIMIT 200",
        (tenant_id,),
    )
    summary = {"mailboxes":0,"processed_messages":0,"errors":0}
    for row in rows:
        if row.status != "active":
            continue
        summary["mailboxes"] += 1
        try:
            credentials = session.execute(
                "SELECT api_key_cipher,email_state,enabled FROM mailbox_sync_credentials_by_mailbox "
                "WHERE tenant_id=%s AND mailbox_id=%s",
                (tenant_id,row.mailbox_id),
            ).one()
            if not credentials or not credentials.enabled:
                continue
            key = decrypt_mail_sync_key(credentials.api_key_cipher)
            result = sync_mailbox_once(
                session,tenant_id,row.mailbox_id,row.email,row.stalwart_account_id,key,
            )
            summary["processed_messages"] += result["processed"]
        except Exception:
            summary["errors"] += 1
            log.exception("Tenant-triggered email sync failed for mailbox %s", row.mailbox_id)
    return summary
