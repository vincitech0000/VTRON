"""Evidence-based reconciliation for ambiguous campaign provider sends.

No function in this module submits or retries a message. Unknown attempts can
only be resolved by a verified Meta status callback or an explicit audited
workspace-admin decision supported by an external evidence reference.
"""
import base64
import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal
from uuid import UUID, uuid5, NAMESPACE_URL

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, model_validator

from .auth import workspace_admin
from .campaign_dispatch import DispatchBlocked, register_provider_message

router = APIRouter()
META_PROVIDER_NAMES = {"meta", "meta-whatsapp", "whatsapp-cloud-api"}
ATTEMPT_PENDING_STATES = {"started", "unknown"}


@dataclass(frozen=True)
class MetaCorrelationIdentity:
    tenant_id: UUID
    dispatch_id: UUID
    attempt_number: int
    provider: str = "meta"


def _utc(value: datetime | None = None) -> datetime:
    current = value or datetime.now(timezone.utc)
    return current.replace(tzinfo=timezone.utc) if current.tzinfo is None else current.astimezone(timezone.utc)


def _b64(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def create_meta_correlation_token(tenant_id: UUID, dispatch_id: UUID, attempt_number: int, secret: str) -> str:
    """Create the signed value to send as Meta biz_opaque_callback_data."""
    if attempt_number < 1 or not isinstance(secret, str) or len(secret) < 32:
        raise DispatchBlocked("Meta correlation token configuration is invalid")
    payload = {"v": 1, "p": "meta", "t": str(tenant_id), "d": str(dispatch_id), "a": attempt_number}
    encoded = _b64(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signed = ("vytron-meta-correlation:v1." + encoded).encode("ascii")
    signature = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    token = "v1." + encoded + "." + signature
    if len(token) > 512:
        raise DispatchBlocked("Meta correlation token exceeds the provider limit")
    return token


def verify_meta_correlation_token(token: str, expected_tenant_id: UUID, secret: str) -> MetaCorrelationIdentity:
    if not isinstance(token, str) or not token or len(token) > 512:
        raise DispatchBlocked("Meta correlation token is missing or invalid")
    if not isinstance(secret, str) or len(secret) < 32:
        raise DispatchBlocked("Meta correlation secret is unavailable")
    try:
        version, encoded, supplied_signature = token.split(".", 2)
        if version != "v1" or not encoded or len(supplied_signature) != 64:
            raise ValueError("token format")
        signed = ("vytron-meta-correlation:v1." + encoded).encode("ascii")
        expected_signature = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected_signature, supplied_signature.casefold()):
            raise ValueError("signature")
        raw = base64.urlsafe_b64decode(encoded + "=" * ((4 - len(encoded) % 4) % 4))
        payload = json.loads(raw.decode("utf-8"))
        if not isinstance(payload, dict) or payload.get("v") != 1 or payload.get("p") != "meta":
            raise ValueError("payload")
        tenant_id = UUID(str(payload["t"]))
        dispatch_id = UUID(str(payload["d"]))
        attempt_number = payload["a"]
        if tenant_id != expected_tenant_id or type(attempt_number) is not int or attempt_number < 1:
            raise ValueError("identity")
    except (ValueError, KeyError, TypeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DispatchBlocked("Meta correlation token could not be verified") from exc
    return MetaCorrelationIdentity(tenant_id, dispatch_id, attempt_number)


def _insert_audit(
    session: Any, *, tenant_id: UUID, dispatch_id: UUID, audit_id: UUID,
    attempt_number: int, actor_user_id: UUID | None, action: str,
    before_state: str, after_state: str, provider: str,
    provider_message_id: str | None, evidence_type: str,
    evidence_reference: str, evidence_note: str,
    provider_event_id: str | None, created_at: datetime,
) -> bool:
    result = session.execute(
        "INSERT INTO campaign_provider_reconciliation_audit_by_dispatch "
        "(tenant_id,dispatch_id,audit_id,attempt_number,actor_user_id,action,before_state,"
        "after_state,provider,provider_message_id,evidence_type,evidence_reference,"
        "evidence_note,provider_event_id,created_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) IF NOT EXISTS",
        (tenant_id, dispatch_id, audit_id, attempt_number, actor_user_id,
         action, before_state, after_state, provider, provider_message_id,
         evidence_type, evidence_reference[:500], evidence_note[:2000],
         provider_event_id, created_at),
    ).one()
    return bool(getattr(result, "applied", False))


def _get_attempt_provider(session: Any, tenant_id: UUID, dispatch_id: UUID, attempt_number: int) -> str:
    row = session.execute(
        "SELECT provider FROM campaign_dispatch_attempts_by_dispatch "
        "WHERE tenant_id=%s AND dispatch_id=%s AND attempt_number=%s",
        (tenant_id, dispatch_id, attempt_number),
    ).one()
    if not row or not getattr(row, "provider", None):
        raise DispatchBlocked("Provider attempt does not exist")
    return str(row.provider)


def _transition_attempt(
    session: Any, tenant_id: UUID, dispatch_id: UUID, attempt_number: int,
    provider: str, target_state: str, provider_message_id: str | None,
    now: datetime, *, allow_verified_provider_correction: bool = False,
) -> tuple[str, bool]:
    row = session.execute(
        "SELECT provider,state,provider_message_id FROM campaign_dispatch_attempts_by_dispatch "
        "WHERE tenant_id=%s AND dispatch_id=%s AND attempt_number=%s",
        (tenant_id, dispatch_id, attempt_number),
    ).one()
    if not row:
        raise DispatchBlocked("Provider attempt does not exist in this tenant")
    if str(getattr(row, "provider", "") or "").casefold() != provider.casefold():
        raise DispatchBlocked("Provider attempt does not match the evidence source")
    state = str(getattr(row, "state", "") or "").casefold()
    existing_message_id = getattr(row, "provider_message_id", None)
    if state == target_state:
        if (existing_message_id or None) != (provider_message_id or None):
            raise DispatchBlocked("Attempt is already reconciled with different provider evidence")
        return state, False
    verified_correction = (
        allow_verified_provider_correction
        and provider.casefold() == "meta"
        and state == "rejected"
        and target_state == "accepted"
    )
    if state not in ATTEMPT_PENDING_STATES and not verified_correction:
        raise DispatchBlocked("Only started or unknown attempts can be reconciled")
    if existing_message_id and (existing_message_id != provider_message_id):
        raise DispatchBlocked("Attempt already has a different provider message ID")
    result = session.execute(
        "UPDATE campaign_dispatch_attempts_by_dispatch SET state=%s,finished_at=%s,"
        "provider_message_id=%s,error_code=%s WHERE tenant_id=%s AND dispatch_id=%s "
        "AND attempt_number=%s IF state=%s",
        (target_state, now, provider_message_id, None, tenant_id, dispatch_id,
         attempt_number, state),
    ).one()
    if bool(getattr(result, "applied", False)):
        return state, True
    latest = session.execute(
        "SELECT state,provider_message_id FROM campaign_dispatch_attempts_by_dispatch "
        "WHERE tenant_id=%s AND dispatch_id=%s AND attempt_number=%s",
        (tenant_id, dispatch_id, attempt_number),
    ).one()
    if (
        latest
        and str(getattr(latest, "state", "") or "").casefold() == target_state
        and (getattr(latest, "provider_message_id", None) or None) == (provider_message_id or None)
    ):
        return target_state, False
    raise DispatchBlocked("Provider attempt changed concurrently; reload before deciding")


def _apply_dispatch_projection(
    session: Any, tenant_id: UUID, dispatch_id: UUID,
    target_status: str, now: datetime, error_code: str | None = None,
    *, allow_verified_callback_correction: bool = False,
) -> None:
    """Advance both projections without downgrading a later callback."""
    rank = {"queued": 0, "sending": 1, "sent": 2, "failed": 3, "suppressed": 3, "delivered": 4}
    if target_status not in {"sent", "failed", "delivered"}:
        raise DispatchBlocked("Unsupported reconciliation projection state")
    by_id = session.execute(
        "SELECT campaign_id,status FROM campaign_dispatch_by_id WHERE tenant_id=%s AND dispatch_id=%s",
        (tenant_id, dispatch_id),
    ).one()
    if not by_id:
        raise DispatchBlocked("Dispatch projection is missing")
    campaign_id = by_id.campaign_id
    projections = (
        ("campaign_dispatch_by_id", "tenant_id=%s AND dispatch_id=%s", (tenant_id, dispatch_id)),
        ("campaign_dispatch_by_campaign", "tenant_id=%s AND campaign_id=%s AND dispatch_id=%s",
         (tenant_id, campaign_id, dispatch_id)),
    )
    for table, where, params in projections:
        row = session.execute(f"SELECT status FROM {table} WHERE {where}", params).one()
        if not row:
            raise DispatchBlocked("A campaign dispatch projection is missing")
        current = str(getattr(row, "status", "") or "").casefold()
        if current == target_status:
            continue
        if current not in rank:
            raise DispatchBlocked("Dispatch projection is in an incompatible state")
        if current == "failed" and target_status == "sent" and allow_verified_callback_correction:
            # A signed provider callback proves the external send was accepted,
            # superseding an earlier operator decision based on incomplete data.
            pass
        elif current in {"failed", "suppressed"} and target_status != "delivered":
            # Do not replace one terminal outcome with another on an out-of-order
            # callback or a later operator decision.
            continue
        if rank[current] > rank[target_status] and not (
            current == "failed" and target_status == "sent" and allow_verified_callback_correction
        ):
            if current in {"delivered", "failed", "suppressed"}:
                continue
            raise DispatchBlocked("Dispatch projection is in an incompatible state")
        if target_status == "sent":
            assignments = "status=%s,updated_at=%s,sent_at=%s,last_error=%s"
            values = (target_status, now, now, None)
        elif target_status == "delivered":
            assignments = "status=%s,updated_at=%s,delivered_at=%s,last_error=%s"
            values = (target_status, now, now, None)
        else:
            assignments = "status=%s,updated_at=%s,failed_at=%s,last_error=%s"
            values = (target_status, now, now, error_code or "provider_reconciliation_not_accepted")
        update = session.execute(
            f"UPDATE {table} SET {assignments} WHERE {where} IF status=%s",
            values + params + (current,),
        ).one()
        if not bool(getattr(update, "applied", False)):
            latest = session.execute(f"SELECT status FROM {table} WHERE {where}", params).one()
            latest_status = str(getattr(latest, "status", "") or "").casefold() if latest else ""
            if latest_status == target_status:
                continue
            if latest_status in rank and rank[latest_status] > rank[target_status]:
                continue
            raise DispatchBlocked("Dispatch projection changed during reconciliation; retry the same request")


def correlate_meta_delivery_event(
    session: Any, tenant_id: UUID, event: Any, correlation_secret: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Resolve an ambiguous Meta attempt from its signed status callback."""
    raw_payload = getattr(event, "raw_payload", None) or {}
    status = raw_payload.get("status") if isinstance(raw_payload, dict) else None
    token = status.get("biz_opaque_callback_data") if isinstance(status, dict) else None
    if not token:
        return {"correlated": False, "reason": "missing_correlation_token"}
    identity = verify_meta_correlation_token(str(token), tenant_id, correlation_secret)
    message_id = str(getattr(event, "provider_message_id", "") or "").strip()
    if not message_id:
        raise DispatchBlocked("Meta callback does not contain a provider message ID")
    current = _utc(now)
    provider = _get_attempt_provider(
        session, tenant_id, identity.dispatch_id, identity.attempt_number
    )
    if provider.casefold() not in META_PROVIDER_NAMES:
        raise DispatchBlocked("Signed Meta callback does not match a Meta provider attempt")
    before, changed = _transition_attempt(
        session, tenant_id, identity.dispatch_id, identity.attempt_number,
        provider, "accepted", message_id, current,
        allow_verified_provider_correction=True,
    )
    register_provider_message(session, tenant_id, provider, message_id, identity.dispatch_id, current)
    event_type = str(getattr(event, "event_type", "") or "").casefold()
    projection = "delivered" if event_type in {"delivered", "read"} else "failed" if event_type == "failed" else "sent"
    _apply_dispatch_projection(
        session, tenant_id, identity.dispatch_id, projection, current,
        # The exact signed token proves that this provider accepted the
        # submission, even if a prior operator decision or a blocked replay
        # left the dispatch projection marked failed.
        allow_verified_callback_correction=True,
    )
    audit_id = uuid5(
        NAMESPACE_URL,
        f"vytron:meta-callback:{tenant_id}:{identity.dispatch_id}:{identity.attempt_number}:{event.provider_event_id}",
    )
    _insert_audit(
        session, tenant_id=tenant_id, dispatch_id=identity.dispatch_id,
        audit_id=audit_id, attempt_number=identity.attempt_number,
        actor_user_id=None,
        action="meta_callback_corrected_operator_rejection" if before == "rejected" else "meta_callback_correlated",
        before_state=before, after_state="accepted", provider=provider,
        provider_message_id=message_id, evidence_type="signed_meta_status_callback",
        evidence_reference=str(event.provider_event_id),
        evidence_note=f"Meta status callback: {event_type}",
        provider_event_id=str(event.provider_event_id), created_at=current,
    )
    return {
        "correlated": True, "dispatch_id": str(identity.dispatch_id),
        "attempt_number": identity.attempt_number, "provider_message_id": message_id,
        "attempt_changed": changed, "projection_status": projection,
    }


class ManualReconciliationInput(BaseModel):
    decision_id: UUID
    decision: Literal["accepted", "not_accepted"]
    evidence_type: Literal["provider_dashboard", "provider_support_case"]
    evidence_reference: str = Field(min_length=3, max_length=500)
    evidence_note: str = Field(min_length=10, max_length=2000)
    provider_message_id: str | None = Field(default=None, min_length=3, max_length=255)

    @model_validator(mode="after")
    def validate_evidence(self):
        if self.evidence_reference.strip() != self.evidence_reference or self.evidence_note.strip() != self.evidence_note:
            raise ValueError("Evidence fields cannot have surrounding whitespace")
        if self.provider_message_id and (
            not self.provider_message_id.strip()
            or self.provider_message_id.strip() != self.provider_message_id
        ):
            raise ValueError("provider_message_id cannot be blank or padded with whitespace")
        if self.decision == "accepted" and not self.provider_message_id:
            raise ValueError("provider_message_id is required when marking accepted")
        if self.decision == "not_accepted" and self.provider_message_id:
            raise ValueError("provider_message_id must be omitted for not_accepted")
        return self


def reconcile_attempt_manually(
    session: Any, tenant_id: UUID, dispatch_id: UUID, attempt_number: int,
    actor_user_id: UUID, body: ManualReconciliationInput,
    now: datetime | None = None,
) -> dict[str, Any]:
    current = _utc(now)
    provider = _get_attempt_provider(session, tenant_id, dispatch_id, attempt_number)
    target = "accepted" if body.decision == "accepted" else "rejected"
    before, changed = _transition_attempt(
        session, tenant_id, dispatch_id, attempt_number, provider,
        target, body.provider_message_id, current,
    )
    if body.decision == "accepted":
        register_provider_message(
            session, tenant_id, provider, body.provider_message_id, dispatch_id, current
        )
        projection = "sent"
    else:
        projection = "failed"
    _apply_dispatch_projection(
        session, tenant_id, dispatch_id, projection, current,
        error_code="provider_manually_confirmed_not_accepted",
    )
    inserted = _insert_audit(
        session, tenant_id=tenant_id, dispatch_id=dispatch_id,
        audit_id=body.decision_id, attempt_number=attempt_number,
        actor_user_id=actor_user_id, action="operator_reconciliation",
        before_state=before, after_state=body.decision, provider=provider,
        provider_message_id=body.provider_message_id, evidence_type=body.evidence_type,
        evidence_reference=body.evidence_reference, evidence_note=body.evidence_note,
        provider_event_id=None, created_at=current,
    )
    if not inserted:
        existing = session.execute(
            "SELECT attempt_number,actor_user_id,action,after_state,provider,"
            "provider_message_id,evidence_type,evidence_reference,evidence_note "
            "FROM campaign_provider_reconciliation_audit_by_dispatch "
            "WHERE tenant_id=%s AND dispatch_id=%s AND audit_id=%s",
            (tenant_id, dispatch_id, body.decision_id),
        ).one()
        expected = (
            attempt_number, actor_user_id, "operator_reconciliation", body.decision,
            provider, body.provider_message_id, body.evidence_type,
            body.evidence_reference, body.evidence_note,
        )
        actual = (
            getattr(existing, "attempt_number", None),
            getattr(existing, "actor_user_id", None),
            getattr(existing, "action", None),
            getattr(existing, "after_state", None),
            getattr(existing, "provider", None),
            getattr(existing, "provider_message_id", None),
            getattr(existing, "evidence_type", None),
            getattr(existing, "evidence_reference", None),
            getattr(existing, "evidence_note", None),
        ) if existing else None
        if actual != expected:
            raise DispatchBlocked("Decision ID was already used for different reconciliation evidence")
    return {
        "dispatch_id": str(dispatch_id), "attempt_number": attempt_number,
        "decision": body.decision, "attempt_changed": changed,
        "audit_record_created": inserted, "automatic_retry": False,
    }


def list_dispatch_attempts(session, tenant_id: UUID, dispatch_id: UUID, limit: int = 50):
    if not 1 <= limit <= 200:
        raise ValueError("limit must be between 1 and 200")
    rows = session.execute(
        "SELECT attempt_number,provider,state,started_at,finished_at,"
        "provider_message_id,error_code FROM campaign_dispatch_attempts_by_dispatch "
        "WHERE tenant_id=%s AND dispatch_id=%s LIMIT %s",
        (tenant_id, dispatch_id, limit),
    )
    items = []
    for row in rows:
        item = {}
        for field in ("attempt_number", "provider", "state", "started_at", "finished_at",
                      "provider_message_id", "error_code"):
            value = getattr(row, field, None)
            if isinstance(value, datetime):
                value = value.isoformat()
            item[field] = value
        items.append(item)
    return {"dispatch_id": str(dispatch_id), "items": items}


def list_reconciliation_audit(session, tenant_id: UUID, dispatch_id: UUID, limit: int = 100):
    if not 1 <= limit <= 200:
        raise ValueError("limit must be between 1 and 200")
    rows = session.execute(
        "SELECT audit_id,attempt_number,actor_user_id,action,before_state,after_state,"
        "provider,provider_message_id,evidence_type,evidence_reference,evidence_note,"
        "provider_event_id,created_at FROM campaign_provider_reconciliation_audit_by_dispatch "
        "WHERE tenant_id=%s AND dispatch_id=%s LIMIT %s",
        (tenant_id, dispatch_id, limit),
    )
    items = []
    for row in rows:
        item = {}
        for field in ("audit_id", "attempt_number", "actor_user_id", "action", "before_state",
                      "after_state", "provider", "provider_message_id", "evidence_type",
                      "evidence_reference", "evidence_note", "provider_event_id", "created_at"):
            value = getattr(row, field, None)
            if isinstance(value, (datetime, UUID)):
                value = str(value) if isinstance(value, UUID) else value.isoformat()
            item[field] = value
        items.append(item)
    items.sort(key=lambda item: item.get("created_at") or "", reverse=True)
    return {"dispatch_id": str(dispatch_id), "items": items}


@router.get("/campaign-provider-attempts/{dispatch_id}")
def get_campaign_provider_attempts(dispatch_id: str, request: Request, limit: int = Query(50, ge=1, le=200), user=Depends(workspace_admin)):
    try:
        parsed = UUID(dispatch_id)
    except (TypeError, ValueError):
        raise HTTPException(400, "Invalid dispatch id")
    return list_dispatch_attempts(request.app.state.cassandra_session, UUID(user["tenant_id"]), parsed, limit)


@router.get("/campaign-provider-attempts/{dispatch_id}/audit")
def get_campaign_provider_attempt_audit(dispatch_id: str, request: Request, limit: int = Query(100, ge=1, le=200), user=Depends(workspace_admin)):
    try:
        parsed = UUID(dispatch_id)
    except (TypeError, ValueError):
        raise HTTPException(400, "Invalid dispatch id")
    return list_reconciliation_audit(request.app.state.cassandra_session, UUID(user["tenant_id"]), parsed, limit)


@router.post("/campaign-provider-attempts/{dispatch_id}/{attempt_number}/reconcile")
def post_campaign_provider_attempt_reconciliation(
    dispatch_id: str, attempt_number: int, body: ManualReconciliationInput,
    request: Request, user=Depends(workspace_admin),
):
    try:
        parsed = UUID(dispatch_id)
    except (TypeError, ValueError):
        raise HTTPException(400, "Invalid dispatch id")
    if attempt_number < 1:
        raise HTTPException(400, "Invalid attempt number")
    try:
        return reconcile_attempt_manually(
            request.app.state.cassandra_session, UUID(user["tenant_id"]),
            parsed, attempt_number, UUID(user["user_id"]), body,
        )
    except DispatchBlocked as exc:
        raise HTTPException(409, str(exc)) from exc
