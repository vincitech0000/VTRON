# Campaign dispatch foundation

The provider-neutral dispatch foundation adds a durable Cassandra data model and
safety primitives. It does **not** send messages and does not enable the campaign
launch endpoint.

## Cassandra migration

For an existing installation, apply:

```sh
cqlsh <cassandra-host> 9042 -f database/campaign_dispatch.cql
```

Fresh installs receive the same tables from `database/schema.cql`.

## Safety contract

- Every recipient is checked against the current consent row for the selected
  channel immediately before dispatch preparation. Missing, denied, withdrawn,
  and unknown consent are ineligible.
- Consent is channel-specific; consent for email never authorizes WhatsApp,
  Telegram, or SMS.
- Campaign content must reference a tenant-owned template whose channel matches
  the campaign and whose status is exactly `approved`.
- The idempotency key is deterministic for tenant + campaign + contact + channel.
- Provider configuration is disabled by default. Enabling it requires an
  explicit channel enable flag, provider name, and secret reference. Secret
  values must be supplied by the deployment secret manager and never committed.
- No provider adapter, signed webhook receiver, or delivery worker is enabled
  by this foundation. The campaign launch endpoint remains fail-closed (HTTP
  503) until those pieces and operational controls are implemented.

## Planned dispatch state machine

`queued -> sending -> sent -> delivered`

Terminal/alternate outcomes: `failed`, `suppressed`. Provider callbacks must
be authenticated and deduplicated before they can update delivery state.
A webhook must not be trusted merely because it contains a provider message ID.

## Next implementation steps

1. Add atomic/LWT idempotency reservation and a Cassandra outbox writer.
2. Add provider adapters with separate credential scopes per tenant/provider.
3. Add signed webhook verification and provider-event deduplication.
4. Add a worker with bounded retries, leases, pause/cancel checks, and DLQ.
5. Only then enable launch behind explicit tenant and provider approval checks.
