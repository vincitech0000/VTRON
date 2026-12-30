"""Optional Resend Email API adapter with provider-side idempotency.

The adapter is built per tenant from an externally resolved secret. It is not
registered globally and is not invoked by a sender worker in this increment.
"""
import json
import socket
from datetime import datetime, timezone
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import UUID

from .campaign_dispatch import (
    DispatchBlocked,
    ProviderSendRequest,
    ProviderSendResult,
)
from .campaign_provider_config import load_tenant_provider_config
from .campaign_secrets import CampaignSecretResolver, resolve_campaign_provider_secret


RESEND_EMAILS_URL = "https://api.resend.com/emails"
RESEND_IDEMPOTENCY_WINDOW_SECONDS = 24 * 60 * 60


class ResendProviderError(Exception):
    """A transient Resend failure that may be scheduled through VYTRON retry policy."""

    def __init__(self, message: str, error_code: str):
        if error_code not in {
            "rate_limited",
            "timeout",
            "provider_unavailable",
            "temporary_network_error",
        }:
            raise ValueError("Unsupported transient Resend error code")
        super().__init__(message)
        self.error_code = error_code


class ResendEmailAdapter:
    provider_name = "resend"
    supported_channels = {"email"}
    supports_idempotency = True
    idempotency_window_seconds = RESEND_IDEMPOTENCY_WINDOW_SECONDS

    def __init__(self, credentials: dict[str, Any], opener=None):
        api_key = str(credentials.get("api_key", "")).strip()
        from_email = str(credentials.get("from_email", "")).strip()
        if not api_key or not from_email:
            raise DispatchBlocked("Resend API key and from_email are required")
        try:
            timeout = int(credentials.get("timeout", 10))
        except (TypeError, ValueError) as exc:
            raise DispatchBlocked("Resend provider timeout is invalid") from exc
        if timeout < 3 or timeout > 30:
            raise DispatchBlocked("Resend provider timeout must be between 3 and 30 seconds")
        self.api_key = api_key
        self.from_email = from_email
        self.timeout = timeout
        self.opener = opener or urlopen

    def send(self, request: ProviderSendRequest) -> ProviderSendResult:
        raise DispatchBlocked(
            "Resend requires send_with_idempotency; non-idempotent send is disabled"
        )

    def send_with_idempotency(
        self,
        request: ProviderSendRequest,
        idempotency_key: str,
    ) -> ProviderSendResult:
        if request.channel != "email":
            raise DispatchBlocked("Resend adapter only supports Email campaigns")
        recipient = str(request.recipient or "").strip()
        subject = request.variables.get("subject")
        body = request.variables.get("body")
        if not recipient or not isinstance(subject, str) or not subject.strip():
            raise DispatchBlocked("Email recipient and subject are required")
        if not isinstance(body, str) or not body.strip():
            raise DispatchBlocked("Email body is required")
        if (
            not isinstance(idempotency_key, str)
            or not idempotency_key.strip()
            or len(idempotency_key) > 256
        ):
            raise DispatchBlocked("A valid Resend idempotency key is required")

        payload = {
            "from": self.from_email,
            "to": [recipient],
            "subject": subject[:998],
            "text": body,
        }
        request_body = json.dumps(
            payload, separators=(",", ":"), sort_keys=True
        ).encode("utf-8")
        http_request = Request(
            RESEND_EMAILS_URL,
            data=request_body,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "Idempotency-Key": idempotency_key,
            },
            method="POST",
        )

        try:
            with self.opener(http_request, timeout=self.timeout) as response:
                response_body = response.read(64 * 1024)
        except HTTPError as exc:
            if exc.code == 429:
                raise ResendProviderError(
                    "Resend rate limit reached", "rate_limited"
                ) from exc
            if exc.code >= 500:
                raise ResendProviderError(
                    "Resend service is temporarily unavailable", "provider_unavailable"
                ) from exc
            # A 409 can mean the same key is still in flight or that the payload
            # differs. Do not retry automatically without provider reconciliation.
            raise DispatchBlocked(
                f"Resend rejected the request (HTTP {exc.code}); no automatic retry"
            ) from exc
        except (TimeoutError, socket.timeout) as exc:
            raise ResendProviderError(
                "Resend request timed out", "timeout"
            ) from exc
        except URLError as exc:
            raise ResendProviderError(
                "Resend network request failed", "temporary_network_error"
            ) from exc
        except OSError as exc:
            raise ResendProviderError(
                "Resend network request failed", "temporary_network_error"
            ) from exc

        try:
            result = json.loads(response_body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            # The request may have been accepted. Retry only with the same
            # provider idempotency key so the API can replay its first result.
            raise ResendProviderError(
                "Resend returned an unreadable response", "provider_unavailable"
            ) from exc
        message_id = result.get("id") if isinstance(result, dict) else None
        if not isinstance(message_id, str) or not message_id.strip():
            raise ResendProviderError(
                "Resend response omitted the message ID", "provider_unavailable"
            )
        return ProviderSendResult(
            provider_message_id=message_id.strip(),
            accepted_at=datetime.now(timezone.utc),
        )

    def verify_webhook(self, headers: dict[str, str], body: bytes):
        raise DispatchBlocked(
            "Resend delivery webhook verification is not installed"
        )


def create_tenant_resend_email_adapter(
    session,
    tenant_id: UUID,
    secret_resolver: CampaignSecretResolver,
    opener=None,
) -> ResendEmailAdapter:
    """Build a Resend adapter only from this tenant's enabled Email config."""
    config = load_tenant_provider_config(session, tenant_id, "email")
    if not config or not config["enabled"]:
        raise DispatchBlocked("Tenant Email provider is not enabled")
    if str(config["provider"]).casefold() != "resend":
        raise DispatchBlocked("Tenant Email provider is not Resend")
    raw_secret = resolve_campaign_provider_secret(
        tenant_id, config["credential_ref"], secret_resolver
    )
    try:
        credentials = json.loads(raw_secret)
    except (TypeError, ValueError) as exc:
        raise DispatchBlocked("Tenant Resend credential secret is not valid JSON") from exc
    if not isinstance(credentials, dict):
        raise DispatchBlocked("Tenant Resend credential secret must be a JSON object")
    return ResendEmailAdapter(credentials, opener=opener)
