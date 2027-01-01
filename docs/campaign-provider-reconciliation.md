# Campaign provider outcome reconciliation

This workflow is deliberately fail-closed. A provider send exception after submission begins is an **unknown outcome**, not a retryable failure. An unknown or started attempt cannot be reused by the sender.

## Cassandra migration

Apply these migrations in order:

1. `database/campaign_provider_attempts.cql`
2. `database/campaign_delivery_state.cql` (if not already applied)
3. `database/campaign_provider_reconciliation.cql`

All tables use the `vytron` keyspace. Apply the migration to every production datacenter using the approved schema rollout procedure before deploying the API.

## Meta WhatsApp correlation

Configure these server-side environment variables:

- `VYTRON_META_APP_SECRET`: Meta App Secret used to verify `X-Hub-Signature-256`.
- `VYTRON_META_WEBHOOK_VERIFY_TOKEN`: independent random token used for Meta's GET webhook challenge.
- `VYTRON_PROVIDER_CORRELATION_SECRET`: random secret of at least 32 characters used to sign VYTRON's per-attempt opaque callback token.

Never expose these values to the browser or commit them to the repository. Store them in the deployment secret manager.

Configure Meta's webhook URL as:

`POST /v1/webhooks/meta/whatsapp/{tenant_id}`

The GET endpoint at the same path handles Meta's subscription challenge. The POST handler verifies the HMAC over the exact raw request body, persists each normalized status callback, and correlates a callback only when its `biz_opaque_callback_data` contains a valid VYTRON token.

The future Meta send adapter must call `create_meta_correlation_token(tenant_id, dispatch_id, attempt_number, secret)` and include the returned value as `biz_opaque_callback_data` in the Cloud API message payload. Meta echoes that opaque value in status callbacks; the WAMID from the callback is then mapped to the exact attempt, including when the initial send response was lost. The token is signed and tenant-bound; it includes no recipient details.

A valid callback without the opaque token is still accepted as a delivery event, but VYTRON does not guess a dispatch from recipient or timestamp. Invalid signed correlation data is not trusted.

A signed Meta callback is stronger evidence than a prior operator decision based on an incomplete provider lookup. If an operator previously marked the attempt `not_accepted`, a later valid signed callback for the exact token/WAMID may correct that attempt to `accepted`. The correction is recorded as `meta_callback_corrected_operator_rejection` with the previous state in the audit trail. An operator cannot perform this correction manually or override another provider message ID.

## Operator decisions

Workspace owners and admins can inspect attempts and audit history:

- `GET /v1/campaign-provider-attempts/{dispatch_id}`
- `GET /v1/campaign-provider-attempts/{dispatch_id}/audit`

To resolve an unknown attempt, an owner/admin submits:

`POST /v1/campaign-provider-attempts/{dispatch_id}/{attempt_number}/reconcile`

The request must include a unique `decision_id`, decision (`accepted` or `not_accepted`), evidence type (`provider_dashboard` or `provider_support_case`), evidence reference and a written evidence note. An `accepted` decision additionally requires the provider message ID. These actions are recorded with the actor ID, before/after state, provider correlation and evidence details.

- `accepted` maps the provider message ID and advances the dispatch projection to sent unless a later delivery state is already present.
- `not_accepted` marks the attempt rejected and the dispatch failed. It does **not** queue another attempt.
- Conflicting, unsupported or already-resolved decisions return a conflict. The API never guesses a provider outcome.

Cassandra does not provide a cross-partition transaction for the attempt row, dispatch projections and audit row. Each step is idempotent/guarded so the same decision or verified callback can be replayed to repair a partial operation; no replay path resubmits the message.

## Telegram

Telegram Bot API success responses can contain a message ID, but Telegram does not provide WhatsApp-style delivery status callbacks. Inbound bot updates are not delivery receipts and must never be used to infer whether a campaign send was delivered. An ambiguous Telegram send remains blocked until an authorized operator records independent provider evidence.

## Rollout boundary

This work adds correlation primitives, webhook intake, manual reconciliation and audit visibility. It does not install or enable a live WhatsApp/Telegram outbound adapter. The adapter must add the Meta opaque token before Meta sending can safely use automatic callback correlation. Do not enable outbound dispatch based on this migration alone.
