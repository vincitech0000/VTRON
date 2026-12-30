"""Fail-closed preflight for a single reserved campaign dispatch.

This module prepares an immutable provider request but deliberately does not
call a provider. A real sender must add provider-side idempotency and a
lease-backed send claim before enabling external side effects.
"""
import json
from dataclasses import dataclass
from typing import Any, Callable
from uuid import UUID

from .campaign_dispatch import (
    DispatchBlocked,
    ProviderSendRequest,
    check_recipient_consent,
    check_approved_template,
)
from .campaign_provider_config import load_tenant_provider_config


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
        "SELECT campaign_id,contact_id,channel,status,attempt_count,template_id "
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
    if dispatch.template_id and not content.get("template_id"):
        content["template_id"] = str(dispatch.template_id)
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

    request = ProviderSendRequest(
        tenant_id=tenant_id,
        campaign_id=dispatch.campaign_id,
        dispatch_id=dispatch_id,
        contact_id=dispatch.contact_id,
        channel=dispatch.channel,
        template_id=template.template_id,
        recipient=recipient,
        variables={key: value for key, value in content.items() if key != "template_id"},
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