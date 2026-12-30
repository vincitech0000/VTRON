"""Owner-managed, tenant-isolated Stalwart domains and mailboxes.

Stalwart v0.16+ exposes configuration through JMAP management objects. The
Stalwart management API token is a server-side deployment secret and is never
accepted from or returned to a tenant.
"""
import json
import os
import re
import ssl
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from uuid import UUID, uuid4

import dns.exception
import dns.resolver
from fastapi import APIRouter, Depends, HTTPException, Request as FastAPIRequest
from pydantic import BaseModel, Field
from cryptography.fernet import Fernet

from .auth import owner

router = APIRouter()
JMAP_CAPABILITIES = ["urn:ietf:params:jmap:core", "urn:stalwart:jmap"]
DOMAIN_TXT_PREFIX = "_vytron-verification"
DOMAIN_RE = re.compile(r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
LOCAL_PART_RE = re.compile(r"^[a-z0-9](?:[a-z0-9._+-]{0,62}[a-z0-9])?$")
MIN_QUOTA_BYTES = 1024 * 1024
MAX_QUOTA_BYTES = 100 * 1024 * 1024 * 1024
DEFAULT_QUOTA_BYTES = 5 * 1024 * 1024 * 1024


class StalwartJmapError(RuntimeError):
    """A sanitized error returned by or while contacting Stalwart."""


class StalwartJmapClient:
    """Small JMAP management client; TLS verification remains enabled."""

    def __init__(self, base_url: str, api_token: str, opener=None, timeout: int = 12):
        parsed = urlsplit((base_url or "").strip())
        if parsed.scheme != "https" or not parsed.netloc:
            raise StalwartJmapError("STALWART_API_URL must be an HTTPS origin")
        if not api_token or not api_token.strip():
            raise StalwartJmapError("Stalwart management API token is not configured")
        self.url = base_url.rstrip("/") + "/jmap/"
        self.api_token = api_token.strip()
        self.opener = opener or urlopen
        self.timeout = min(max(int(timeout), 3), 30)

    def _call(self, method: str, arguments: dict) -> dict:
        payload = json.dumps({
            "using": JMAP_CAPABILITIES,
            "methodCalls": [[method, arguments, "vytron"]],
        }, separators=(",", ":")).encode("utf-8")
        request = Request(
            self.url,
            data=payload,
            headers={
                "Authorization": f"Bearer {self.api_token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with self.opener(request, timeout=self.timeout) as response:
                raw = response.read(1024 * 1024)
        except HTTPError as exc:
            # Never echo request bodies, credentials or provider response bodies.
            raise StalwartJmapError(f"Stalwart management API returned HTTP {exc.code}") from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise StalwartJmapError("Stalwart management API is unavailable") from exc
        try:
            envelope = json.loads(raw.decode("utf-8"))
            responses = envelope.get("methodResponses")
            if not isinstance(responses, list):
                raise ValueError()
            response = next(
                item for item in responses
                if isinstance(item, list) and len(item) == 3 and item[2] == "vytron"
            )
            method_name, result, _tag = response
            if method_name == "error" or not isinstance(result, dict):
                raise StalwartJmapError("Stalwart rejected the management operation")
            if method_name != method:
                raise StalwartJmapError("Stalwart returned an unexpected management response")
            return result
        except StalwartJmapError:
            raise
        except (UnicodeDecodeError, ValueError, KeyError, StopIteration, TypeError):
            raise StalwartJmapError("Stalwart returned an invalid JMAP response")

    def _find_domain(self, domain_name: str):
        query = self._call("x:Domain/query", {
            "filter": {"name": domain_name},
            "limit": 5,
        })
        ids = query.get("ids", [])
        if not isinstance(ids, list) or not ids:
            return None
        fetched = self._call("x:Domain/get", {
            "ids": ids,
            "properties": ["name", "description"],
        })
        for item in fetched.get("list", []):
            if item.get("name", "").casefold() == domain_name:
                return item
        return None

    def ensure_domain(self, domain_name: str, marker: str) -> str:
        existing = self._find_domain(domain_name)
        if existing:
            if existing.get("description") != marker:
                raise StalwartJmapError("This domain already exists in Stalwart outside this VYTRON claim")
            return str(existing["id"])
        result = self._call("x:Domain/set", {
            "create": {
                "new1": {
                    "name": domain_name,
                    "description": marker,
                    "aliases": {},
                    "certificateManagement": {"@type": "Manual"},
                    "dkimManagement": {"@type": "Automatic"},
                    "dnsManagement": {"@type": "Manual"},
                    "subAddressing": {"@type": "Enabled"},
                    "allowRelaying": False,
                }
            }
        })
        created = result.get("created", {}).get("new1")
        if not isinstance(created, dict) or not created.get("id"):
            raise StalwartJmapError("Stalwart did not confirm domain creation")
        return str(created["id"])

    def _find_account(self, local_part: str, domain_id: str, marker: str):
        query = self._call("x:Account/query", {
            "filter": {
                "operator": "AND",
                "conditions": [{"name": local_part}, {"domainId": domain_id}],
            },
            "limit": 5,
        })
        ids = query.get("ids", [])
        if not isinstance(ids, list) or not ids:
            return None
        fetched = self._call("x:Account/get", {
            "ids": ids,
            "properties": ["name", "domainId", "description", "emailAddress"],
        })
        for item in fetched.get("list", []):
            if item.get("name", "").casefold() == local_part and str(item.get("domainId")) == domain_id:
                if item.get("description") != marker:
                    raise StalwartJmapError("This mailbox already exists in Stalwart outside this VYTRON claim")
                return item
        return None

    def ensure_account(
        self, local_part: str, domain_id: str, display_name: str,
        password: str, quota_bytes: int, marker: str,
    ) -> str:
        existing = self._find_account(local_part, domain_id, marker)
        if existing:
            return str(existing["id"])
        result = self._call("x:Account/set", {
            "create": {
                "new1": {
                    "@type": "User",
                    "name": local_part,
                    "domainId": domain_id,
                    "description": marker,
                    "credentials": {"0": {"@type": "Password", "secret": password}},
                    "memberGroupIds": {},
                    "roles": {"@type": "User"},
                    "permissions": {"@type": "Inherit"},
                    "quotas": {"maxDiskQuota": quota_bytes},
                    "aliases": {},
                    "encryptionAtRest": {"@type": "Disabled"},
                }
            }
        })
        created = result.get("created", {}).get("new1")
        if not isinstance(created, dict) or not created.get("id"):
            raise StalwartJmapError("Stalwart did not confirm mailbox creation")
        return str(created["id"])

    def reset_password(self, account_id: str, password: str):
        result = self._call("x:Account/set", {
            "update": {account_id: {"credentials/0/secret": password}}
        })
        if account_id not in result.get("updated", {}):
            raise StalwartJmapError("Stalwart did not confirm the mailbox password update")

    def ensure_mail_sync_api_key(self, account_id: str, mailbox_id: UUID) -> tuple[str, str]:
        """Create a read-only per-mailbox JMAP API key.

        Stalwart's management identity must have impersonate and sysApiKey*
        permissions so the key is issued for the target mailbox account.
        Orphaned keys with this exact VYTRON description are removed first;
        this makes a retry safe if the previous request failed before Cassandra
        persisted the one-time secret.
        """
        description = f"VYTRON-Mail-Inbox-Sync:{mailbox_id}"
        query = self._call("x:ApiKey/query", {
            "accountId": account_id,
            "limit": 100,
        })
        ids = query.get("ids", [])
        if ids:
            fetched = self._call("x:ApiKey/get", {
                "accountId": account_id,
                "ids": ids,
                "properties": ["description"],
            })
            stale = [
                item["id"] for item in fetched.get("list", [])
                if item.get("description") == description and item.get("id")
            ]
            if stale:
                self._call("x:ApiKey/set", {"accountId": account_id, "destroy": stale})
        read_permissions = {
            name: True for name in (
                "authenticate",
                "jmapMailboxGet",
                "jmapEmailGet",
                "jmapEmailQuery",
                "jmapEmailChanges",
            )
        }
        result = self._call("x:ApiKey/set", {
            "accountId": account_id,
            "create": {
                "new1": {
                    "description": description,
                    "permissions": {"@type": "Replace", "permissions": read_permissions},
                    "allowedIps": {},
                }
            },
        })
        created = result.get("created", {}).get("new1")
        if not isinstance(created, dict) or not created.get("id") or not created.get("secret"):
            raise StalwartJmapError("Stalwart did not return a mailbox sync API key")
        return str(created["id"]), str(created["secret"])


class MailDomainInput(BaseModel):
    name: str = Field(min_length=3, max_length=253)


class MailboxInput(BaseModel):
    domain: str = Field(min_length=3, max_length=253)
    local_part: str = Field(min_length=1, max_length=64)
    display_name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=12, max_length=200)
    quota_bytes: int = Field(default=DEFAULT_QUOTA_BYTES, ge=MIN_QUOTA_BYTES, le=MAX_QUOTA_BYTES)


class MailboxPasswordInput(BaseModel):
    password: str = Field(min_length=12, max_length=200)


def _tenant_id(user) -> UUID:
    return UUID(user["tenant_id"])


def _normalize_domain(value: str) -> str:
    raw = (value or "").strip().rstrip(".")
    try:
        normalized = raw.encode("idna").decode("ascii").lower()
    except UnicodeError:
        raise HTTPException(422, "Domain name is invalid")
    if not DOMAIN_RE.fullmatch(normalized):
        raise HTTPException(422, "Enter a valid fully qualified domain name")
    return normalized


def _normalize_local_part(value: str) -> str:
    normalized = (value or "").strip().lower()
    if not LOCAL_PART_RE.fullmatch(normalized) or ".." in normalized:
        raise HTTPException(422, "Mailbox local part is invalid")
    return normalized


def _session(request):
    return request.app.state.cassandra_session


def _stalwart(request) -> StalwartJmapClient:
    injected = getattr(request.app.state, "stalwart_jmap", None)
    if injected is not None:
        return injected
    base_url = os.getenv("STALWART_API_URL", "").strip()
    token = os.getenv("STALWART_API_TOKEN", "").strip()
    if not base_url or not token:
        raise HTTPException(503, "Stalwart management is not configured")
    try:
        return StalwartJmapClient(base_url, token, timeout=int(os.getenv("STALWART_API_TIMEOUT", "12")))
    except (StalwartJmapError, ValueError) as exc:
        raise HTTPException(503, str(exc)) from exc


def _dns_txt_values(record_name: str) -> list[str]:
    try:
        answers = dns.resolver.resolve(record_name, "TXT", lifetime=4)
    except (dns.exception.DNSException, OSError):
        return []
    values = []
    for answer in answers:
        chunks = getattr(answer, "strings", None)
        if chunks:
            values.append(b"".join(chunks).decode("utf-8", errors="replace"))
        else:
            values.append(str(answer).strip('"'))
    return values


def _domain_marker(tenant_id: UUID) -> str:
    return f"VYTRON-DOMAIN:{tenant_id}"


def _mailbox_marker(mailbox_id: UUID) -> str:
    return f"VYTRON-MAILBOX:{mailbox_id}"


def _mail_sync_cipher():
    key = os.getenv("VYTRON_MAIL_SYNC_KEY", "").strip().encode("ascii", errors="ignore")
    try:
        return Fernet(key)
    except (ValueError, TypeError):
        raise HTTPException(503, "VYTRON_MAIL_SYNC_KEY must be a generated Fernet key")


def _activate_mailbox_sync(session, tenant_id: UUID, mailbox_id: UUID, email: str,
                           stalwart_account_id: str, stalwart: StalwartJmapClient):
    api_key_id, api_key_secret = stalwart.ensure_mail_sync_api_key(stalwart_account_id, mailbox_id)
    cipher = _mail_sync_cipher()
    encrypted = cipher.encrypt(api_key_secret.encode("utf-8")).decode("ascii")
    now = datetime.now(timezone.utc)
    shard = mailbox_id.int % 16
    session.execute(
        "INSERT INTO mailbox_sync_credentials_by_mailbox "
        "(tenant_id,mailbox_id,email,stalwart_account_id,api_key_id,api_key_cipher,enabled,email_state,last_sync_at,created_at,updated_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (tenant_id, mailbox_id, email, stalwart_account_id, api_key_id, encrypted, True, None, None, now, now),
    )
    session.execute(
        "INSERT INTO mailbox_sync_registry_by_shard "
        "(shard,tenant_id,mailbox_id,email,stalwart_account_id,enabled,created_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s)",
        (shard, tenant_id, mailbox_id, email, stalwart_account_id, True, now),
    )
    return {"enabled": True, "api_key_id": api_key_id}


def _lwt_applied(row) -> bool:
    if row is None:
        return False
    if hasattr(row, "applied"):
        return bool(row.applied)
    if hasattr(row, "[applied]"):
        return bool(getattr(row, "[applied]"))
    try:
        return bool(row[0])
    except (TypeError, IndexError, KeyError):
        return False


def _domain_claim(session, domain_name: str):
    return session.execute(
        "SELECT tenant_id,verification_token,verification_status,status,stalwart_domain_id,created_at,updated_at "
        "FROM mail_domain_claims_by_name WHERE domain_name=%s",
        (domain_name,),
    ).one()


def _mailbox_claim(session, email: str):
    return session.execute(
        "SELECT tenant_id,mailbox_id,status FROM mailbox_claims_by_email WHERE email=%s",
        (email,),
    ).one()


@router.get("/mail/domains")
def list_mail_domains(request: FastAPIRequest, user=Depends(owner)):
    tenant_id = _tenant_id(user)
    rows = _session(request).execute(
        "SELECT domain_name,verification_status,status,verification_token,stalwart_domain_id,created_at,updated_at "
        "FROM mail_domains_by_tenant WHERE tenant_id=%s",
        (tenant_id,),
    )
    items = []
    for row in rows:
        items.append({
            "domain": row.domain_name,
            "verification_status": row.verification_status,
            "status": row.status,
            "verification_record": ({
                "record_type": "TXT",
                "record_name": f"{DOMAIN_TXT_PREFIX}.{row.domain_name}",
                "record_value": f"vytron-verification={row.verification_token}",
            } if row.verification_status == "pending" else None),
            "stalwart_domain_id": row.stalwart_domain_id,
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        })
    return {"items": items}


@router.post("/mail/domains", status_code=202)
def register_mail_domain(body: MailDomainInput, request: FastAPIRequest, user=Depends(owner)):
    tenant_id = _tenant_id(user)
    domain_name = _normalize_domain(body.name)
    session = _session(request)
    now = datetime.now(timezone.utc)
    token = uuid4().hex + uuid4().hex
    result = session.execute(
        "INSERT INTO mail_domain_claims_by_name "
        "(domain_name,tenant_id,verification_token,verification_status,status,stalwart_domain_id,created_at,updated_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
        (domain_name, tenant_id, token, "pending", "pending_verification", None, now, now),
    ).one()
    if not _lwt_applied(result):
        existing = _domain_claim(session, domain_name)
        if not existing or existing.tenant_id != tenant_id:
            raise HTTPException(409, "This mail domain is already claimed")
        # Preserve the canonical remote ID and verification state on a retry.
        token = existing.verification_token
        status = existing.status
        verification_status = existing.verification_status
        remote_id = existing.stalwart_domain_id
        created_at = existing.created_at or now
        updated_at = existing.updated_at or now
    else:
        status, verification_status = "pending_verification", "pending"
        remote_id, created_at, updated_at = None, now, now
    session.execute(
        "INSERT INTO mail_domains_by_tenant "
        "(tenant_id,domain_name,verification_status,status,verification_token,stalwart_domain_id,created_at,updated_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
        (tenant_id, domain_name, verification_status, status, token, remote_id, created_at, updated_at),
    )
    return {
        "domain": domain_name,
        "status": status,
        "verification": {
            "record_type": "TXT",
            "record_name": f"{DOMAIN_TXT_PREFIX}.{domain_name}",
            "record_value": f"vytron-verification={token}",
        },
    }


@router.post("/mail/domains/{domain_name}/verify")
def verify_mail_domain(domain_name: str, request: FastAPIRequest, user=Depends(owner)):
    tenant_id = _tenant_id(user)
    normalized = _normalize_domain(domain_name)
    session = _session(request)
    claim = _domain_claim(session, normalized)
    if not claim or claim.tenant_id != tenant_id:
        raise HTTPException(404, "Mail domain not found")
    if claim.status == "active" and claim.stalwart_domain_id:
        return {"domain": normalized, "status": "active", "verification_status": "verified"}
    record_name = f"{DOMAIN_TXT_PREFIX}.{normalized}"
    expected = f"vytron-verification={claim.verification_token}"
    if expected not in _dns_txt_values(record_name):
        raise HTTPException(409, f"DNS TXT verification record not found at {record_name}")
    try:
        remote_id = _stalwart(request).ensure_domain(normalized, _domain_marker(tenant_id))
    except StalwartJmapError as exc:
        raise HTTPException(502, str(exc)) from exc
    now = datetime.now(timezone.utc)
    session.execute(
        "UPDATE mail_domain_claims_by_name SET verification_status=%s,status=%s,stalwart_domain_id=%s,updated_at=%s "
        "WHERE domain_name=%s",
        ("verified", "active", remote_id, now, normalized),
    )
    session.execute(
        "UPDATE mail_domains_by_tenant SET verification_status=%s,status=%s,stalwart_domain_id=%s,updated_at=%s "
        "WHERE tenant_id=%s AND domain_name=%s",
        ("verified", "active", remote_id, now, tenant_id, normalized),
    )
    return {"domain": normalized, "status": "active", "verification_status": "verified"}


@router.get("/mailboxes")
def list_mailboxes(request: FastAPIRequest, limit: int = 100, user=Depends(owner)):
    if not 1 <= limit <= 200:
        raise HTTPException(422, "Limit must be between 1 and 200")
    tenant_id = _tenant_id(user)
    rows = _session(request).execute(
        "SELECT mailbox_id,email,domain_name,display_name,quota_bytes,status,created_at,updated_at "
        "FROM mailboxes_by_tenant WHERE tenant_id=%s LIMIT %s",
        (tenant_id, limit),
    )
    items = []
    for row in rows:
        sync = _session(request).execute(
            "SELECT enabled FROM mailbox_sync_credentials_by_mailbox WHERE tenant_id=%s AND mailbox_id=%s",
            (tenant_id, row.mailbox_id),
        ).one()
        items.append({
            "mailbox_id": str(row.mailbox_id),
            "email": row.email,
            "domain": row.domain_name,
            "display_name": row.display_name,
            "quota_bytes": row.quota_bytes,
            "status": row.status,
            "shared_inbox_sync_enabled": bool(sync and sync.enabled),
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        })
    return {"items": items}


@router.post("/mailboxes", status_code=201)
def create_mailbox(body: MailboxInput, request: FastAPIRequest, user=Depends(owner)):
    tenant_id = _tenant_id(user)
    domain_name = _normalize_domain(body.domain)
    local_part = _normalize_local_part(body.local_part)
    email = f"{local_part}@{domain_name}"
    session = _session(request)
    domain_claim = _domain_claim(session, domain_name)
    if not domain_claim or domain_claim.tenant_id != tenant_id or domain_claim.status != "active" or not domain_claim.stalwart_domain_id:
        raise HTTPException(404, "Verified mail domain not found")
    now = datetime.now(timezone.utc)
    proposed_mailbox_id = uuid4()
    claim_insert = session.execute(
        "INSERT INTO mailbox_claims_by_email (email,tenant_id,mailbox_id,status,created_at,updated_at) "
        "VALUES (%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
        (email, tenant_id, proposed_mailbox_id, "provisioning", now, now),
    ).one()
    if _lwt_applied(claim_insert):
        mailbox_id = proposed_mailbox_id
        session.execute(
            "INSERT INTO mailboxes_by_tenant "
            "(tenant_id,mailbox_id,email,domain_name,stalwart_account_id,display_name,quota_bytes,status,created_at,updated_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (tenant_id, mailbox_id, email, domain_name, None, body.display_name, body.quota_bytes, "provisioning", now, now),
        )
    else:
        existing_claim = _mailbox_claim(session, email)
        if not existing_claim or existing_claim.tenant_id != tenant_id or existing_claim.status != "provisioning":
            raise HTTPException(409, "This email address is already in use")
        mailbox_id = existing_claim.mailbox_id
    marker = _mailbox_marker(mailbox_id)
    try:
        stalwart = _stalwart(request)
        remote_id = stalwart.ensure_account(
            local_part, str(domain_claim.stalwart_domain_id), body.display_name,
            body.password, body.quota_bytes, marker,
        )
        sync_result = _activate_mailbox_sync(
            session, tenant_id, mailbox_id, email, remote_id, stalwart
        )
    except (StalwartJmapError, HTTPException) as exc:
        # Keep the provisioning reservation: retry repairs the account/API-key
        # relationship, including a key created before a Cassandra interruption.
        detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
        raise HTTPException(502, f"{detail}. Retry this mailbox request to finish shared Inbox setup.") from exc
    now = datetime.now(timezone.utc)
    session.execute(
        "UPDATE mailboxes_by_tenant SET stalwart_account_id=%s,status=%s,updated_at=%s "
        "WHERE tenant_id=%s AND mailbox_id=%s",
        (remote_id, "active", now, tenant_id, mailbox_id),
    )
    session.execute(
        "UPDATE mailbox_claims_by_email SET status=%s,updated_at=%s WHERE email=%s",
        ("active", now, email),
    )
    return {
        "mailbox_id": str(mailbox_id),
        "email": email,
        "domain": domain_name,
        "status": "active",
        "quota_bytes": body.quota_bytes,
        "shared_inbox_sync": "enabled" if sync_result["enabled"] else "disabled",
        "message": "Mailbox provisioned. Its read-only sync key is encrypted; the mailbox password is not stored by VYTRON.",
    }


@router.post("/mailboxes/{mailbox_id}/enable-inbox-sync")
def enable_mailbox_inbox_sync(mailbox_id: str, request: FastAPIRequest, user=Depends(owner)):
    try:
        mid = UUID(mailbox_id)
    except ValueError:
        raise HTTPException(400, "Invalid mailbox id")
    tenant_id = _tenant_id(user)
    session = _session(request)
    row = session.execute(
        "SELECT email,stalwart_account_id,status FROM mailboxes_by_tenant "
        "WHERE tenant_id=%s AND mailbox_id=%s",
        (tenant_id, mid),
    ).one()
    if not row:
        raise HTTPException(404, "Mailbox not found")
    if row.status != "active" or not row.stalwart_account_id:
        raise HTTPException(409, "Mailbox is not active")
    existing = session.execute(
        "SELECT api_key_id,enabled FROM mailbox_sync_credentials_by_mailbox "
        "WHERE tenant_id=%s AND mailbox_id=%s",
        (tenant_id, mid),
    ).one()
    if existing and existing.enabled:
        return {"mailbox_id": mailbox_id, "shared_inbox_sync": "enabled"}
    try:
        _activate_mailbox_sync(
            session, tenant_id, mid, row.email, str(row.stalwart_account_id), _stalwart(request)
        )
    except (StalwartJmapError, HTTPException) as exc:
        detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
        raise HTTPException(502, detail) from exc
    return {"mailbox_id": mailbox_id, "shared_inbox_sync": "enabled"}


@router.put("/mailboxes/{mailbox_id}/password")
def reset_mailbox_password(mailbox_id: str, body: MailboxPasswordInput, request: FastAPIRequest, user=Depends(owner)):
    try:
        mid = UUID(mailbox_id)
    except ValueError:
        raise HTTPException(400, "Invalid mailbox id")
    tenant_id = _tenant_id(user)
    session = _session(request)
    row = session.execute(
        "SELECT email,stalwart_account_id,status FROM mailboxes_by_tenant "
        "WHERE tenant_id=%s AND mailbox_id=%s",
        (tenant_id, mid),
    ).one()
    if not row:
        raise HTTPException(404, "Mailbox not found")
    if row.status != "active" or not row.stalwart_account_id:
        raise HTTPException(409, "Mailbox is not active")
    try:
        _stalwart(request).reset_password(str(row.stalwart_account_id), body.password)
    except StalwartJmapError as exc:
        raise HTTPException(502, str(exc)) from exc
    now = datetime.now(timezone.utc)
    session.execute(
        "UPDATE mailboxes_by_tenant SET updated_at=%s WHERE tenant_id=%s AND mailbox_id=%s",
        (now, tenant_id, mid),
    )
    return {"mailbox_id": mailbox_id, "email": row.email, "password_updated": True}
