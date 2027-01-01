"""Fail-closed preflight and guarded execution for campaign dispatches.

External sends require a live claim, fresh tenant-scoped eligibility checks,
and an adapter that provides provider-side idempotency. The isolated sender
worker is disabled by default and campaign launch remains HTTP 503.
"""
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable
from uuid import UUID

from .campaign_dispatch import (
    DispatchBlocked,
    ProviderSendRequest,
    ProviderSendResult,
    recipient_idempotency_key,
    register_provider_message,
    check_recipient_consent,
    check_approved_template,
)
from .campaign_provider_config import load_tenant_provider_config
from .campaign_unsubscribe import create_unsubscribe_page_url, create_unsubscribe_url
from .campaign_send_claims import (
    DispatchSendClaim,
    dispatch_send_shard,
    verify_dispatch_send_claim,
)
from .campaign_idempotency_windows import reserve_provider_idempotency_window
from .campaign_provider_attempts import (
    begin_provider_send_attempt,
    finish_provider_send_attempt,
)
from .telemetry import record_campaign_delivery_event


class DispatchReconciliationError(DispatchBlocked):
    """Provider may have accepted a send; replay with the same idempotency key."""


@dataclass(frozen=True)
class PreparedCampaignDispatch:
    request: ProviderSendRequest
    provider: str
    attempt_count: int


RecipientResolver = Callable[[Any, UUID, UUID, str], str | None]


def default_campaign_recipient_resolver(session, tenant_id, contact_id, channel):
    """Resolve only unambiguous native recipient fields; fail closed otherwise."""
    if channel == "email":
        column = "email"
    elif channel in {"whatsapp", "sms"}:
        column = "phone"
    else:
        # Telegram requires an account/chat binding, not a phone-number guess.
        return None
    row = session.execute(
        f"SELECT {column} FROM contacts_by_tenant WHERE tenant_id=%s AND contact_id=%s",
        (tenant_id, contact_id),
    ).one()
    value = getattr(row, column, None) if row else None
    return str(value).strip() if value else None


def prepare_campaign_dispatch_attempt(
    session: Any,
    tenant_id: UUID,
    dispatch_id: UUID,
    recipient_resolver: RecipientResolver = default_campaign_recipient_resolver,
) -> PreparedCampaignDispatch:
    """Revalidate every dispatch gate and build a request without sending it."""
    dispatch = session.execute(
        "SELECT campaign_id,contact_id,channel,status,attempt_count "
        "FROM campaign_dispatch_by_id WHERE tenant_id=%s AND dispatch_id=%s",
        (tenant_id, dispatch_id),
    ).one()
    if not dispatch:
        raise DispatchBlocked("Dispatch does not exist in this tenant")
    if str(dispatch.status or "").casefold() != "queued":
        raise DispatchBlocked("Dispatch is not queued for a new attempt")

    campaign = session.execute(
        "SELECT channel,status,content_json FROM campaigns_by_tenant "
        "WHERE tenant_id=%s AND campaign_id=%s",
        (tenant_id, dispatch.campaign_id),
    ).one()
    if not campaign:
        raise DispatchBlocked("Campaign does not exist in this tenant")
    if campaign.channel != dispatch.channel:
        raise DispatchBlocked("Dispatch channel no longer matches its campaign")
    if str(campaign.status or "").casefold() not in {"sending", "running"}:
        raise DispatchBlocked("Campaign is not in an active sending state")

    consent = check_recipient_consent(
        session, tenant_id, dispatch.contact_id, dispatch.channel
    )
    if not consent.eligible:
        raise DispatchBlocked("Recipient is no longer eligible: " + str(consent.reason))

    try:
        content = json.loads(campaign.content_json or "{}")
    except (TypeError, ValueError) as exc:
        raise DispatchBlocked("Campaign content is invalid") from exc
    if not isinstance(content, dict):
        raise DispatchBlocked("Campaign content must be an object")
    template = check_approved_template(session, tenant_id, dispatch.channel, content)
    if not template.eligible or not template.template_id:
        raise DispatchBlocked("Campaign template is not eligible: " + str(template.reason))

    provider_config = load_tenant_provider_config(session, tenant_id, dispatch.channel)
    if not provider_config or not provider_config["enabled"]:
        raise DispatchBlocked("Tenant provider is not enabled for this channel")

    recipient = recipient_resolver(
        session, tenant_id, dispatch.contact_id, dispatch.channel
    )
    if not recipient:
        raise DispatchBlocked("Recipient address is unavailable for this channel")

    variables = (
        {"subject": template.subject, "body": template.body}
        if dispatch.channel == "email"
        else {"body": template.body}
    )
    # Add a signed unsubscribe URL when configured. The Resend adapter fails
    # closed if it is absent, preventing marketing Email from going out without
    # both a visible link and RFC 8058 one-click headers.
    if dispatch.channel == "email":
        try:
            variables["unsubscribe_url"] = create_unsubscribe_url(tenant_id, dispatch.contact_id)
            variables["unsubscribe_page_url"] = create_unsubscribe_page_url(tenant_id, dispatch.contact_id)
        except Exception:
            variables.pop("unsubscribe_url", None)
            variables.pop("unsubscribe_page_url", None)

    request = ProviderSendRequest(
        tenant_id=tenant_id,
        campaign_id=dispatch.campaign_id,
        dispatch_id=dispatch_id,
        contact_id=dispatch.contact_id,
        channel=dispatch.channel,
        template_id=template.template_id,
        recipient=recipient,
        variables=variables,
    )
    return PreparedCampaignDispatch(
        request=request,
        provider=str(provider_config["provider"]),
        attempt_count=int(dispatch.attempt_count or 0) + 1,
    )


def send_prepared_campaign_dispatch(prepared, adapter):
    """Intentionally fail closed until an adapter exposes provider idempotency."""
    if str(getattr(adapter, "provider_name", "")).casefold() != prepared.provider.casefold():
        raise DispatchBlocked("Provider adapter does not match tenant configuration")
    if not bool(getattr(adapter, "supports_idempotency", False)):
        raise DispatchBlocked(
            "Provider adapter does not guarantee idempotent sends; no message was sent"
        )
    send_with_key = getattr(adapter, "send_with_idempotency", None)
    if not callable(send_with_key):
        raise DispatchBlocked("Provider adapter is missing send_with_idempotency")
    # Stable across retries so a provider can suppress duplicate submissions.
    from .campaign_dispatch import recipient_idempotency_key
    key = recipient_idempotency_key(
        prepared.request.tenant_id,
        prepared.request.campaign_id,
        prepared.request.contact_id,
        prepared.request.channel,
    )
    return send_with_key(prepared.request, idempotency_key=key)


def _mark_dispatch_provider_accepted(
    session: Any,
    prepared: PreparedCampaignDispatch,
    result: ProviderSendResult,
) -> None:
    """Persist provider correlation before exposing the accepted state."""
    message_id = str(result.provider_message_id or "").strip()
    if not message_id:
        raise DispatchReconciliationError("Provider accepted no trackable message identifier")
    if not isinstance(result.accepted_at, datetime):
        raise DispatchReconciliationError("Provider acceptance timestamp is invalid")
    accepted_at = (
        result.accepted_at.replace(tzinfo=timezone.utc)
        if result.accepted_at.tzinfo is None
        else result.accepted_at.astimezone(timezone.utc)
    )
    request = prepared.request

    # Persist correlation first. If the process crashes after provider
    # acceptance, a retry with the same provider idempotency key can recover
    # this same message ID and finish the projection updates.
    try:
        register_provider_message(
            session,
            request.tenant_id,
            prepared.provider,
            message_id,
            request.dispatch_id,
            accepted_at,
        )
    except DispatchBlocked as exc:
        raise DispatchReconciliationError(
            "Provider acceptance could not be correlated; replay for reconciliation"
        ) from exc

    update_by_id = session.execute(
        "UPDATE campaign_dispatch_by_id SET status=%s,attempt_count=%s,provider=%s,"
        "provider_message_id=%s,updated_at=%s,sent_at=%s,last_error=%s "
        "WHERE tenant_id=%s AND dispatch_id=%s IF status=%s",
        (
            "sent", prepared.attempt_count, prepared.provider, message_id,
            accepted_at, accepted_at, None, request.tenant_id,
            request.dispatch_id, "queued",
        ),
    ).one()
    if not bool(getattr(update_by_id, "applied", False)):
        existing = session.execute(
            "SELECT status,provider,provider_message_id FROM campaign_dispatch_by_id "
            "WHERE tenant_id=%s AND dispatch_id=%s",
            (request.tenant_id, request.dispatch_id),
        ).one()
        if not (
            existing
            and str(existing.status or "").casefold() in {"sent", "delivered", "failed"}
            and (
                not getattr(existing, "provider", None)
                or existing.provider == prepared.provider
            )
            and (
                not getattr(existing, "provider_message_id", None)
                or existing.provider_message_id == message_id
            )
        ):
            raise DispatchReconciliationError("Dispatch state changed before provider acceptance was recorded")

    update_by_campaign = session.execute(
        "UPDATE campaign_dispatch_by_campaign SET status=%s,attempt_count=%s,provider=%s,"
        "provider_message_id=%s,updated_at=%s,sent_at=%s,last_error=%s "
        "WHERE tenant_id=%s AND campaign_id=%s AND dispatch_id=%s IF status=%s",
        (
            "sent", prepared.attempt_count, prepared.provider, message_id,
            accepted_at, accepted_at, None, request.tenant_id,
            request.campaign_id, request.dispatch_id, "queued",
        ),
    ).one()
    if not bool(getattr(update_by_campaign, "applied", False)):
        existing = session.execute(
            "SELECT status,provider,provider_message_id FROM campaign_dispatch_by_campaign "
            "WHERE tenant_id=%s AND campaign_id=%s AND dispatch_id=%s",
            (request.tenant_id, request.campaign_id, request.dispatch_id),
        ).one()
        if not (
            existing
            and str(existing.status or "").casefold() in {"sent", "delivered", "failed"}
            and (
                not getattr(existing, "provider", None)
                or existing.provider == prepared.provider
            )
            and (
                not getattr(existing, "provider_message_id", None)
                or existing.provider_message_id == message_id
            )
        ):
            raise DispatchReconciliationError("Campaign dispatch projection could not be reconciled")

    record_campaign_delivery_event(
        session,
        request.tenant_id,
        request.campaign_id,
        request.dispatch_id,
        request.channel,
        "sent",
        accepted_at,
    )


def send_claimed_campaign_dispatch(
    session: Any,
    tenant_id: UUID,
    dispatch_id: UUID,
    claim: DispatchSendClaim,
    adapter: Any,
    recipient_resolver: RecipientResolver = default_campaign_recipient_resolver,
    now: datetime | None = None,
) -> ProviderSendResult:
    """Run preflight and an idempotent provider send under a live send claim.

    The caller owns claim release. A claim must remain live for the bounded
    provider request; provider adapters must enforce a timeout shorter than
    the lease or renew it while waiting.
    """
    if not isinstance(claim, DispatchSendClaim):
        raise DispatchBlocked("A valid outbound dispatch claim is required")
    if (
        claim.tenant_id != tenant_id
        or claim.dispatch_id != dispatch_id
        or claim.shard != dispatch_send_shard(tenant_id, dispatch_id)
    ):
        raise DispatchBlocked("Dispatch claim does not match the tenant dispatch")

    if not verify_dispatch_send_claim(session, claim, now=now):
        raise DispatchBlocked("Dispatch send claim is missing, expired or no longer owned")

    prepared = prepare_campaign_dispatch_attempt(
        session, tenant_id, dispatch_id, recipient_resolver
    )
    if (
        prepared.request.tenant_id != claim.tenant_id
        or prepared.request.dispatch_id != claim.dispatch_id
    ):
        raise DispatchBlocked("Prepared dispatch does not match its send claim")
    if not verify_dispatch_send_claim(session, claim, now=now):
        raise DispatchBlocked("Dispatch send claim expired during preflight")

    if (
        str(getattr(adapter, "provider_name", "")).casefold()
        != prepared.provider.casefold()
        or not bool(getattr(adapter, "supports_idempotency", False))
        or not callable(getattr(adapter, "send_with_idempotency", None))
    ):
        raise DispatchBlocked("Provider adapter does not satisfy the idempotent send contract")
    idempotency_key = recipient_idempotency_key(
        prepared.request.tenant_id,
        prepared.request.campaign_id,
        prepared.request.contact_id,
        prepared.request.channel,
    )
    reserve_provider_idempotency_window(
        session,
        tenant_id,
        dispatch_id,
        prepared.provider,
        idempotency_key,
        getattr(adapter, "idempotency_window_seconds", 0),
        now=now,
    )
    if not verify_dispatch_send_claim(session, claim, now=now):
        raise DispatchBlocked("Dispatch send claim expired before provider submission")

    attempt = begin_provider_send_attempt(
        session,
        tenant_id,
        dispatch_id,
        prepared.attempt_count,
        prepared.provider,
        idempotency_key,
        now=now,
    )
    try:
        result = send_prepared_campaign_dispatch(prepared, adapter)
    except Exception as exc:
        # Once the provider call begins, an exception may mean the remote
        # service accepted the message but the response was lost. Record this
        # as unknown and require explicit reconciliation; never assume safe retry.
        finish_provider_send_attempt(
            session, attempt, "unknown", error_code=type(exc).__name__, now=now
        )
        raise DispatchReconciliationError(
            "Provider send outcome is unknown; reconciliation is required before retry"
        ) from exc
    if not isinstance(result, ProviderSendResult):
        finish_provider_send_attempt(
            session, attempt, "unknown", error_code="invalid_provider_result", now=now
        )
        raise DispatchReconciliationError("Provider adapter returned an invalid send result")
    _mark_dispatch_provider_accepted(session, prepared, result)
    if not finish_provider_send_attempt(
        session, attempt, "accepted",
        provider_message_id=result.provider_message_id, now=now,
    ):
        raise DispatchReconciliationError(
            "Provider accepted the message but durable attempt journal could not be finalized"
        )
    return result
