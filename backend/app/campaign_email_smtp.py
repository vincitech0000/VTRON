"""Tenant-configured SMTP email adapter.

The adapter is constructed per tenant after resolving that tenant's external
credential reference. It is not registered globally and is not called by any
campaign sender yet.
"""
import json
import smtplib
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import make_msgid
from typing import Any
from uuid import UUID

from .campaign_dispatch import (
    DispatchBlocked,
    ProviderSendRequest,
    ProviderSendResult,
)
from .campaign_provider_config import load_tenant_provider_config
from .campaign_secrets import CampaignSecretResolver, resolve_campaign_provider_secret


class SmtpEmailAdapter:
    provider_name = "smtp"
    supported_channels = {"email"}

    def __init__(self, credentials: dict[str, Any], smtp_factory=None, smtp_ssl_factory=None):
        host = str(credentials.get("host", "")).strip()
        from_email = str(credentials.get("from_email", "")).strip()
        try:
            port = int(credentials.get("port", 587))
        except (TypeError, ValueError) as exc:
            raise DispatchBlocked("SMTP provider port is invalid") from exc
        if not host or not from_email or not 1 <= port <= 65535:
            raise DispatchBlocked("SMTP provider configuration is incomplete")
        username = str(credentials.get("username", "") or "")
        password = str(credentials.get("password", "") or "")
        if bool(username) != bool(password):
            raise DispatchBlocked("SMTP username and password must be configured together")
        self.host = host
        self.port = port
        self.from_email = from_email
        self.username = username
        self.password = password
        self.use_ssl = bool(credentials.get("use_ssl", False))
        self.starttls = bool(credentials.get("starttls", not self.use_ssl))
        if self.use_ssl and self.starttls:
            raise DispatchBlocked("SMTP SSL and STARTTLS cannot both be enabled")
        try:
            self.timeout = min(max(int(credentials.get("timeout", 10)), 3), 30)
        except (TypeError, ValueError) as exc:
            raise DispatchBlocked("SMTP provider timeout is invalid") from exc
        self.smtp_factory = smtp_factory or smtplib.SMTP
        self.smtp_ssl_factory = smtp_ssl_factory or smtplib.SMTP_SSL

    def send(self, request: ProviderSendRequest) -> ProviderSendResult:
        if request.channel != "email":
            raise DispatchBlocked("SMTP adapter only supports Email campaigns")
        recipient = str(request.recipient or "").strip()
        subject = request.variables.get("subject")
        body = request.variables.get("body")
        if not recipient or not isinstance(subject, str) or not subject.strip():
            raise DispatchBlocked("Email recipient and subject are required")
        if not isinstance(body, str) or not body.strip():
            raise DispatchBlocked("Email body is required")
        message = EmailMessage()
        message["Subject"] = subject[:998]
        message["From"] = self.from_email
        message["To"] = recipient
        message["Message-ID"] = make_msgid()
        message.set_content(body)
        factory = self.smtp_ssl_factory if self.use_ssl else self.smtp_factory
        with factory(self.host, self.port, timeout=self.timeout) as smtp:
            if self.starttls and not self.use_ssl:
                smtp.starttls()
            if self.username:
                smtp.login(self.username, self.password)
            refused = smtp.send_message(message)
        if refused and recipient in refused:
            raise DispatchBlocked("SMTP server refused the campaign recipient")
        message_id = str(message["Message-ID"] or "").strip()
        if not message_id:
            raise DispatchBlocked("SMTP server accepted no trackable message identifier")
        return ProviderSendResult(
            provider_message_id=message_id,
            accepted_at=datetime.now(timezone.utc),
        )

    def verify_webhook(self, headers: dict[str, str], body: bytes):
        raise DispatchBlocked("SMTP adapter does not provide delivery webhooks")


def create_tenant_smtp_email_adapter(
    session,
    tenant_id: UUID,
    secret_resolver: CampaignSecretResolver,
    smtp_factory=None,
    smtp_ssl_factory=None,
) -> SmtpEmailAdapter:
    """Build an SMTP adapter only from this tenant's enabled SMTP configuration."""
    config = load_tenant_provider_config(session, tenant_id, "email")
    if not config or not config["enabled"]:
        raise DispatchBlocked("Tenant Email provider is not enabled")
    if str(config["provider"]).casefold() != "smtp":
        raise DispatchBlocked("Tenant Email provider is not SMTP")
    raw_secret = resolve_campaign_provider_secret(
        tenant_id, config["credential_ref"], secret_resolver
    )
    try:
        credentials = json.loads(raw_secret)
    except (TypeError, ValueError) as exc:
        raise DispatchBlocked("Tenant SMTP credential secret is not valid JSON") from exc
    if not isinstance(credentials, dict):
        raise DispatchBlocked("Tenant SMTP credential secret must be a JSON object")
    return SmtpEmailAdapter(credentials, smtp_factory, smtp_ssl_factory)
