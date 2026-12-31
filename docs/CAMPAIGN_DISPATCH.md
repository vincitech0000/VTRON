# Campaign dispatch queue and provider contract

The repository now supports guarded, tenant-scoped Resend Email campaign dispatch.
Only Resend Email is enabled for outbound campaigns, and only after tenant
provider configuration, an approved Email template, recipient consent, an
external tenant-bound secret, a valid Svix signing secret, and the optional
campaign sender worker are configured. WhatsApp, Telegram and SMS remain
fail-closed until provider-specific send idempotency and callback adapters are
implemented and verified.

The historical sections below describe how the dispatch pipeline was added;
the current operational procedure is in the Resend and scheduled-campaign
sections near the end of this document and in docs/PRODUCTION_RUNBOOK.md.

## Existing installations

Apply the expanded migration after the original campaign dispatch migration:

```sh
cqlsh <cassandra-host> 9042 -f database/campaign_dispatch_queue.cql
```

The idempotency reservation and outbox append use one Cassandra conditional
batch. Both tables share the same deterministic shard partition. The LWT
ensures only the first request for a tenant/campaign/contact/channel key
appends an outbox event; duplicate requests receive the original dispatch ID.

The outbox is a durable handoff, not proof of delivery. The campaign sender
consumer materializes missing dispatch projections, claims each dispatch and
submits only through an installed adapter that declares provider-side
idempotency. The worker is opt-in and is not started by the default Compose
profile.

## Provider contract

CampaignProviderAdapter defines send() and verify_webhook(). Adapters must be
registered explicitly at application startup. Configuration alone cannot
activate a provider: the matching adapter must also be installed. There are
the Resend Email adapter is installed for the Email channel. WhatsApp, Telegram
and SMS adapters are not installed.

The Resend webhook path is implemented using Svix signature verification,
provider-event deduplication, dispatch correlation and the delivery-state
worker. Campaign launch remains unavailable for WhatsApp, Telegram and SMS.

## Webhook verification and intake primitives

The queue migration also creates campaign_webhook_events_by_shard. Provider
adapters can use verify_hmac_sha256_webhook() for providers whose documented
signature scheme is HMAC-SHA256 over timestamp + dot + raw request body. This
helper enforces a bounded timestamp window and constant-time signature
comparison. It is not a universal signature format: each provider adapter must
map the provider's official headers and exact signing algorithm. Unsupported
signature schemes must fail closed.

After successful provider-specific verification, the adapter may construct a
VerifiedDeliveryEvent and call reserve_verified_webhook_event(). The verified
event row and a generic outbox event are appended in one Cassandra conditional
batch. Repeated provider event IDs do not create another outbox event.

The public Resend webhook route is enabled at
`POST /v1/webhooks/resend/{tenant_id}`. It resolves the tenant's configured
webhook secret, verifies the raw body and Svix headers, normalizes the event
and reserves it in the Cassandra callback inbox/outbox. Unsupported signature
schemes and uncorrelated provider messages fail closed. Never accept a callback
based only on its JSON body or provider message ID.


## Delivery-state processor and worker

The delivery-state migration is `database/campaign_delivery_state.cql`. It adds
tenant/provider-scoped provider-message correlation and a per-dispatch callback
processing ledger. Apply it after `campaign_dispatch.cql` and
`campaign_dispatch_queue.cql`; fresh installations receive the same tables
from `database/schema.cql`.

When a provider adapter accepts a message, it must persist the returned provider
message ID with `register_provider_message()`. The delivery worker relays
durable Cassandra outbox records to Kafka, then applies only normalized
`campaign.delivery.webhook.received` envelopes. Raw webhook requests must
first pass the provider adapter's signature verification and
`reserve_verified_webhook_event()`.

Delivery callbacks are correlated by tenant, provider, and provider message ID.
The processing ledger stays pending until the dispatch projections are updated,
so a worker restart can replay an interrupted callback. Duplicate callbacks
are ignored after completion. Delivery states are monotonic: an older `sent`
callback cannot replace `delivered`, while a later `delivered` callback can
correct a prior provider `failed` state.

The Docker Compose service is `campaign-delivery-worker`. It is isolated from
the API and workflow worker. The delivery worker does not send messages; the separate campaign sender
worker performs Resend submissions. Unrecognized outbox events are
published for other Kafka consumer groups and ignored by this delivery
processor.

The worker currently uses a single-process-per-consumer-group relay pattern.
For multi-replica outbox relaying, add a Cassandra lease/claim protocol before
scaling this service horizontally. Provider adapters must register provider
message IDs after acceptance; provider credentials and public webhook routes
remain unconfigured. Cassandra LWT behavior and end-to-end Kafka/Cassandra
recovery still require integration testing against a real cluster.


## Retry policy and campaign delivery reports

Transient provider failures can be scheduled with `schedule_dispatch_retry()`.
The policy uses exponential backoff beginning at 30 seconds, caps each delay at
one hour, and stops after five attempts. Only explicitly classified transient
codes are accepted; invalid recipients, consent withdrawals, missing provider
configuration, and other permanent failures must not be retried. The retry
schedule is persisted in `campaign_dispatch_retry_by_shard`, included in the
fresh schema, and added to `database/campaign_delivery_state.cql`.

The tenant-scoped endpoint `GET /v1/campaigns/{campaign_id}/report` summarizes
dispatch statuses, pending recipients, attempts, delivered rate, and completion
rate. It reads only the campaign partition belonging to the authenticated
tenant and currently caps reports at 5,000 dispatch records. Campaign Studio
now exposes a Report action and displays these metrics.

Retry scheduling is consumed by the opt-in sender worker. Resend is the only
adapter that declares provider-side idempotency. The sender rechecks current
campaign state, tenant/dispatch ownership, channel consent, approved template,
tenant provider settings and recipient address before each attempt. Provider
idempotency expiry is tracked; a retry is stopped once the provider's declared
idempotency window has elapsed.


## Tenant-scoped provider settings

Workspace owners can manage channel configuration through:

- `GET /v1/campaign-providers`
- `PUT /v1/campaign-providers/{channel}`
- `DELETE /v1/campaign-providers/{channel}`

Supported channels are WhatsApp, Telegram, Email and SMS. Writes require the
authenticated user's owner role. Each row is partitioned by tenant and channel.
The API accepts external `secret://` and `vault://` references, or a tenant-bound
`env://<tenant-uuid>/<alias>` reference; it never accepts a raw credential value.
The built-in environment resolver maps the latter to
`VYTRON_TENANT_SECRET_<TENANT_UUID_HEX>_<ALIAS>`. Vault/secret references require
an injected secret-manager resolver and fail closed until one is installed. List and write
responses report only whether a reference is configured and never echo the
reference itself. The reference remains stored in Cassandra, so access to the
Cassandra cluster and backups must be restricted accordingly.

The environment resolver and injectable secret-resolver contract are available,
Vault/secret-manager references require an injected resolver; the built-in
resolver only supports tenant-bound env references. A saved provider row alone
is not dispatch-ready. Resend Email also requires its signed webhook and
idempotency settings before a campaign can launch. Existing installations
must apply `database/campaign_provider_config.cql`; fresh installs receive
the table from `database/schema.cql`.


## Retry lease coordination

The lease-claim migration is `database/campaign_retry_leases.cql`; apply it
after `database/campaign_delivery_state.cql`. The claim table uses the same
shard and clustering key as the due-retry table. Workers acquire a claim with
a conditional insert (`IF NOT EXISTS`); only one worker wins. A worker may
take over an expired lease using a compare-and-set update against the previous
lease expiry. Claim release is conditional on the current worker ID, preventing
one worker from clearing another worker's claim.

The code exposes bounded claim, renewal, release and completion primitives
with a default 90-second lease. A live owner can renew by compare-and-set;
completion first extends the lease, removes the due row, then releases the
claim. This is not yet an active retry consumer: no sender is
installed, and no worker currently drains or executes these claims. The sender
must renew or finish work within its lease, recheck consent/campaign state
before each attempt, and use provider idempotency where available. Multi-node
Cassandra/Kafka failure testing is still required.


## SMTP Email adapter

An opt-in tenant-scoped SMTP adapter is available as
`create_tenant_smtp_email_adapter()`. It is constructed from the authenticated
tenant's enabled `smtp` provider row and resolves that row's tenant-bound
credential reference. The resolved secret is JSON containing `host`,
`from_email`, and optional `port`, `username`, `password`, `starttls`,
`use_ssl` and `timeout`. Username/password must be supplied together;
STARTTLS and implicit SSL are mutually exclusive. TLS is enabled by default
for non-SSL SMTP. Message subject and body must be supplied by the caller in
the request variables.

This adapter is not used for automatic campaigns because ordinary SMTP
submission does not provide the provider-side idempotency and verified delivery
callback contract required by VYTRON. Resend Email is the supported retry-safe
campaign provider.


## Sender preflight and idempotency gate

The sender preflight module re-reads the tenant dispatch row, campaign state, channel consent, approved tenant template, provider configuration and recipient address immediately before an attempt. Only queued dispatches belonging to a campaign explicitly in sending/running state pass. Email uses the contact email field; WhatsApp/SMS use phone. Telegram fails closed until a tenant contact-to-chat binding resolver is supplied. The module returns a prepared request but does not itself submit it.

The send wrapper requires an adapter to explicitly declare provider-side idempotency and implement send_with_idempotency(request, idempotency_key). The stable tenant/campaign/contact/channel key is reused on retries. The existing SMTP adapter does not provide that guarantee and is therefore blocked from this send wrapper. The optional Resend Email adapter supplies provider-side idempotency for Email. The isolated sender worker consumes only `campaign.dispatch.queued` events through a separate consumer group, retries transient failures through the Cassandra retry queue, and marks permanent preflight failures without sending. It is dormant unless `VYTRON_CAMPAIGN_SENDER_ENABLED=true` is set and is added to Compose under the `campaign-sender` profile. It is not started by the default Compose profile.

Repository-side Resend integration is implemented; no tenant is pre-enabled
and no real send is performed by CI. Before live activation, configure the
tenant's Resend API key and signing secret as an external tenant-bound secret,
apply the documented schema migrations, verify the Resend sender domain and
webhook, run a test send, and complete live Cassandra/Kafka failure-recovery
tests.


## Lease-backed claims for normal outbound sends

The incremental migration is `database/campaign_send_claims.cql`; apply it
after `database/campaign_dispatch_queue.cql`. Fresh installations receive the
same table from `database/schema.cql`.

`claim_queued_dispatch()` first verifies that the tenant-owned dispatch ledger
row is still queued, then acquires a Cassandra LWT claim. The claim key is
`(shard, tenant_id, dispatch_id)`; it records a worker ID, unique lease token,
claim time and expiry. A live claim cannot be acquired by another worker.
Expired claims can be taken over only with a compare-and-set against the old
worker, token and expiry. Renewal and release are also conditional on the
current worker and unique token, so an old worker cannot renew or delete a
replacement worker's lease.

The default lease is 90 seconds and the allowed range is 5–900 seconds. Workers
must stop work when renewal or ownership verification fails. After claiming,
a worker must run the full sender preflight again and verify the live claim
immediately before provider work. Keep provider timeouts within the lease or
renew while waiting. Provider-side idempotency remains mandatory because a
process can crash after a provider accepts a message but before VYTRON records
the result.

These are claim primitives and tests only: there is no normal sender consumer,
no provider with verified idempotency support, no automatic lease reaper, and
no live sending path. Campaign launch remains HTTP 503. Real multi-node
Cassandra LWT behavior and crash-after-acceptance recovery still require
integration testing before activation.


## Optional Resend Email adapter

`backend/app/campaign_email_resend.py` adds an opt-in Email API adapter.
It is constructed per tenant from the enabled `email/resend` provider row and
a tenant-bound secret reference. The secret is JSON containing `api_key` and
`from_email`, with an optional bounded request timeout. It is never stored in
the provider row or returned by the settings API.

The adapter sends over HTTPS to Resend's Email API and supplies the stable
VYTRON recipient idempotency key in the `Idempotency-Key` header. Resend
documents a 24-hour idempotency replay window; the adapter advertises that
window for future retry coordination. A 429, 5xx, timeout or network error is
classified as transient. Other HTTP errors, including 409 idempotency
conflicts, fail closed and require reconciliation rather than blind retries.
A successful response must contain a provider message ID.

The adapter is not globally registered, no tenant is changed or enabled, and
no sender worker invokes it. Resend delivery webhook signature verification
and callback intake are not included. The 24-hour provider window must be
respected by a future retry worker; after that window, it must reconcile
before resubmitting. WhatsApp, Telegram and SMTP remain blocked by the
provider-idempotency send gate.


## Guarded send orchestration

`send_claimed_campaign_dispatch()` now joins the lease claim, sender preflight
and provider-idempotent send contract. It verifies that the claim belongs to
the exact tenant/dispatch, verifies lease ownership, reruns consent, approved
template, campaign state, provider configuration and recipient resolution,
then verifies the lease again immediately before the provider call. It
requires a typed `ProviderSendResult`, stores the provider-message mapping,
and applies conditional updates to both dispatch projections. If a delivery
callback already advanced the same provider message to `delivered` or
`failed`, the accepted-send projection does not overwrite that state. The
provider-message mapping is written first, so the sender can reconcile the
callback race even when the callback processor has not yet copied the provider
ID into the dispatch projection.

The caller must release the lease after recording success or scheduling a
retry. This function is not called by an API route or worker yet. The normal
sender consumer, bounded worker heartbeat, retry reconciliation, provider
webhook verification and real Cassandra integration tests remain outstanding.
Campaign launch stays HTTP 503.


## Dormant campaign sender worker

`backend/app/campaign_sender_worker.py` consumes the shared campaign topic with
its own `vytron-campaign-senders` group, separate from delivery callbacks. A
queue reservation now writes the canonical `campaign.dispatch.queued` event
type into the durable outbox. Duplicate Kafka deliveries are safe because the
worker checks the tenant-owned dispatch row and uses the Cassandra send claim
before re-running preflight and calling the provider.

The first worker release deliberately supports only the tenant-configured
Resend Email adapter. Transient provider errors enter the existing capped
retry queue; due retries are claimed one at a time with the existing retry
lease protocol. Permanent consent/preflight blocks are recorded as suppressed
or failed. Uncertain post-acceptance reconciliation errors do not advance the
Kafka offset; replay uses the same provider idempotency key. Send claims are
released after each bounded attempt; retry claims are completed only after
success, a scheduled replacement retry, or a terminal failure.

Docker Compose defines the worker under the optional `campaign-sender`
profile. It additionally checks `VYTRON_CAMPAIGN_SENDER_ENABLED`, which
defaults to false. Do not enable it until a tenant has explicitly configured
Resend, the Cassandra migrations are applied and verified, and operational
approval is given. Campaign launch is available only for approved, consented Resend Email.
### Optional campaign sender

The sender is intentionally excluded from the default Compose profile. After
the Cassandra campaign migrations are applied and a tenant's Resend provider
has been explicitly configured, start it with:

```sh
VYTRON_CAMPAIGN_SENDER_ENABLED=true docker compose --profile campaign-sender up -d campaign-sender-worker
```

The worker exits without connecting to external services when the enable flag
is false. Do not enable it on production data until provider credentials,
domain verification, webhook verification and Cassandra/Kafka recovery have
been tested.


### Outbox-to-ledger recovery

The sender consumer can repair tenant dispatch projections from the canonical
queued outbox event when a process exits after the idempotency/outbox LWT but
before both ledger projection inserts finish. It validates the tenant,
campaign, contact, channel and deterministic idempotency key, confirms the
campaign belongs to the same tenant and channel, and recreates both query
projections with `IF NOT EXISTS`. Existing progress is never reset. Invalid
or incomplete events are ignored and never sent.


### Provider idempotency expiry protection

The `campaign_provider_idempotency_windows_by_dispatch` table records the
first attempt timestamp, provider identity, exact idempotency key and declared
replay-window length before any external request. An adapter must explicitly
declare `idempotency_window_seconds`; the Resend adapter declares 24 hours.
Retries reuse the original recorded window and fail closed once it expires.
The window begins conservatively before the first network request, so a crash
before submission can shorten the usable retry period but cannot extend it
past the provider's guarantee. Expired retries are marked failed for manual
reconciliation; they are never automatically resubmitted with an expired key.

Existing installations apply `database/campaign_provider_idempotency_windows.cql`
after `database/campaign_send_claims.cql`. Fresh installs receive the same
table from `database/schema.cql`.


## Resend webhook verification and intake

The public endpoint is `POST /v1/webhooks/resend/{tenant_id}`. The tenant
identifier selects an enabled Resend Email provider configuration, while the
tenant's `webhook_secret` is resolved through the same external secret
reference used for the API key. Configure the JSON secret with `api_key`,
`from_email`, and the Resend webhook signing secret `webhook_secret`.
The signing secret is a Svix `whsec_` value and is never returned to the API
client.

The route caps raw request bodies at 1 MiB, verifies the exact raw UTF-8 body
with Svix headers (`svix-id`, `svix-timestamp`, `svix-signature`), and only
then parses JSON. Verified supported email delivery events are deduplicated
using the Svix event ID and written to the Cassandra webhook inbox plus shared
outbox before returning success. Repeated event IDs return 200 as duplicates.
Invalid signatures return 401; missing tenant configuration and Cassandra
storage failures return 503 so Resend can retry. Valid but unsupported event
types are acknowledged and ignored.

Resend's `email.*` event name is preserved in the delivery event history,
while the internal delivery status is normalized separately. Supported
delivery mappings include sent, delayed, delivered, opened/clicked, bounced,
failed, complained and suppressed events. The delivery worker remains the
only component that applies verified webhook outbox events to dispatch
projections. A verified `email.complained` event withdraws the affected
contact's Email consent with a conditional Cassandra update. A later manual
re-consent is preserved when its timestamp is newer than the complaint event,
so delayed webhook retries cannot revoke a newer explicit grant. Configure
the webhook URL and signing secret in Resend only after production
infrastructure and tenant secret storage are ready.


## Delivery event reconciliation and retry leases

The delivery worker now claims each pending callback in Cassandra before
changing a campaign dispatch. A separate tenant/dispatch/event lease row
prevents two worker replicas from applying the same provider event at once.
Claims expire automatically and can be taken over after a worker crash.
Processing rows retain the provider event time, VYTRON's received time,
attempt counts and the latest error for operations visibility. Staleness is
measured from receipt by VYTRON, not the provider's original event time, so
old-but-newly-received provider events are not incorrectly flagged. Failed attempts are deferred using bounded exponential backoff
from 5 seconds up to 5 minutes; the Kafka offset is not committed while the
event is pending or its lease/backoff is active. Successful processing marks
the callback complete and deletes only the matching claim token.

Existing installations apply
`database/campaign_delivery_reconciliation.cql` after
`database/campaign_delivery_state.cql`. Fresh installs include the claims
table and diagnostic fields in `database/schema.cql`.

Owner-only campaign delivery diagnostics are exposed through
`GET /v1/campaigns/{campaign_id}/delivery-operations`. The response lists
pending/stale callback records, attempts and bounded error summaries; all
queries are tenant-scoped and capped to 5,000 dispatches. Results support
bounded pagination with `limit` (1–500, default 100) and `offset` (default
0), plus a `state` filter (`all`, `processed`, `pending`, `stale` or
`dead_letter`). Responses return `total_items` and `has_more` for the
selected filter so the Operations panel can navigate larger callback
histories without truncating them to the first page.


Verified callbacks for provider messages that have no tenant-scoped
VYTRON correlation are acknowledged as unmatched and ignored by the delivery
worker, rather than repeatedly retrying and blocking a Kafka partition. This
covers messages sent outside VYTRON through the same Resend account. Deferred
events expose a `retry_after` timestamp in the owner diagnostics; deferred
claim rows clear their worker owner while retaining the compare-and-set token
until the next attempt is due.


Delivery callback retries are capped at 10 attempts. After the final failed
attempt, the processing row is marked `terminal=true` with the last error;
the Kafka offset can then advance, and the callback remains visible in the
owner diagnostics as `dead_letter`. This avoids an indefinitely failing
provider callback pinning a Kafka partition.

## Owner-controlled dead-letter replay

The incremental migration is
`database/campaign_delivery_replay.cql`; apply it after
`database/campaign_delivery_reconciliation.cql`. Fresh installs include the
replay columns and tables in `database/schema.cql`.

Workspace owners can request a replay through
`POST /v1/campaigns/{campaign_id}/delivery-replays` with the dispatch ID,
provider event ID and an optional operator reason. The API rechecks the
campaign, dispatch and callback under the authenticated tenant, requires the
event to be terminal and unprocessed, and loads the original normalized
payload only from VYTRON's verified callback ledger/history. Legacy dead
letters without a retained payload are rejected rather than reconstructed
from untrusted client input.

Accepted requests are written to the sharded
`campaign_delivery_replay_requests_by_shard` queue with the original
verified payload and an owner audit record in
`campaign_delivery_replay_history_by_dispatch`. The delivery worker drains
this queue independently of Kafka offsets. Every replay command has its own
expiring Cassandra lease; a restarted worker can take over an expired lease.
The worker reopens a terminal processing row with a conditional update, then
uses the regular event claim and idempotent delivery projection path. A crash
after reopening does not lose the command; a crash after applying the callback
is reconciled as already processed on the next lease.

Replay applies a stored delivery callback only. It does not invoke a provider,
send a message, retry an outbound campaign or rewind a Kafka offset. Replays
remain bounded by the existing callback retry policy; another terminal failure
is visible in Operations and can be reviewed by an owner again. Replay history
records the requesting owner, reason, requested time and outcome.



## Exporting delivery operations

Workspace owners can download a CSV page from
`GET /v1/campaigns/{campaign_id}/delivery-operations.csv`. The export is
scoped to the authenticated tenant and campaign, and accepts the same
`state` filter as the Operations endpoint plus an `offset` and a `limit`
(1–500, default 500). The Operations view exports its visible page by passing
its current page size and offset; use the page controls for larger histories. The export
includes callback state, provider event and dispatch identifiers, timestamps,
attempt and replay counts, active lease details, last error and replay
history. Values beginning with spreadsheet formula characters are escaped
before writing the CSV. Responses are marked `no-store`.

This is an owner-only diagnostic export of callback-processing records. It
does not export contact lists, recipient message content or provider secrets,
and it never sends or replays a message. The diagnostics and export scan at most 5,000 dispatches, 10,000 callback
processing rows and 10,000 replay-history rows per request. Requests that
exceed one of these scan budgets fail with HTTP 413 rather than attempting an
unbounded in-memory report.



## Campaign delivery analytics

Fresh installs include
`campaign_delivery_analytics_by_tenant_day` in `database/schema.cql`.
Existing installations must apply
`database/campaign_delivery_analytics.cql` after
`database/campaign_dispatch.cql` before using the delivery analytics report.

The sender records an idempotent `queued` transition when the durable queue
event is materialized, and a `sent` transition after provider acceptance is
correlated to the dispatch. Verified provider callbacks add `delivered`,
`failed` or `suppressed` transitions only when the dispatch state changes.
Preflight terminal failures also record their terminal outcome. The analytics
writer is best-effort: a missing analytics migration or a telemetry write
failure is logged but does not block provider delivery or callback processing.

The report endpoint is
`GET /v1/analytics/campaign-delivery?days=7` (1–30 days). It is tenant-scoped
and reads daily Cassandra partitions by tenant, UTC day and channel. It returns
daily outcome trends, channel performance, normalized failure categories and
the top ten campaigns by completed outcomes. Provider error text and message
payloads are not included. Each request is capped at 10,000 scanned analytics
events and returns HTTP 413 when the selected date range exceeds that budget.

These are dispatch-state transitions, not a live reconstruction of every
recipient's current state. Events begin accumulating after this migration
and instrumentation are deployed; historical dispatch rows are not backfilled.
The dashboard therefore shows a coverage note and should not be treated as a
historical report for periods before instrumentation.


## Current Resend Email launch procedure

1. Verify the tenant owns an Email template whose status is `approved`. Campaign
   content contains that `template_id`, a subject and a body.
2. Capture explicit Email consent for every recipient. Consent for WhatsApp or
   any other channel does not authorize Email.
3. In Resend, verify the sending domain and create an API key. Create a webhook
   for the delivery events supported by the adapter at
   `https://<VYTRON_DOMAIN>/v1/webhooks/resend/<TENANT_UUID>`.
4. Store a JSON object containing `api_key`, `from_email` and
   `webhook_secret` in the backend's protected secret environment under
   `VYTRON_TENANT_SECRET_<TENANT_UUID_HEX_UPPER>_RESEND_CONFIG`. Do not put
   the credential material in Cassandra, the UI, or Git.
5. As the workspace owner, save the provider reference with
   `PUT /v1/campaign-providers/email`:
   ```json
   {"provider":"resend","credential_ref":"env://<TENANT_UUID>/RESEND_CONFIG","enabled":true}
   ```
6. Enable `VYTRON_CAMPAIGN_SENDER_ENABLED=true` in the deployment secret
   environment and start the optional Compose profile:
   ```bash
   docker compose --env-file .env -f docker-compose.production.yml \
     --profile campaign-sender up -d --build campaign-sender-worker
   ```
7. Preview the Email audience in Campaign Studio and queue the campaign. The API
   appends one idempotent Cassandra reservation/outbox event per eligible
   recipient; the separate worker submits it to Resend. The signed webhook
   updates delivery state asynchronously.
8. Confirm the queued/sent/delivered/failed counts and callback health before
   scaling the audience. CI never performs live provider sends.

## Scheduled Email campaigns

The campaign scheduler worker reads the sharded
`campaign_schedule_due_by_shard` index and launches due Email campaigns through
the same tenant, consent, approved-template, provider-idempotency and webhook
gates. Paused/unsupported stale rows are removed. Provider configuration or
transient errors keep the due row available for the next poll. New schedule,
reschedule, pause and resume operations maintain the index.

Existing installations must apply `database/campaign_schedule.cql`. To backfill
campaigns scheduled before that migration, pass explicit tenant UUIDs to
`python -m app.backfill_campaign_schedules` using `VYTRON_TENANT_IDS`. The
backfill is bounded per tenant and does not enumerate the tenant registry.
Monitor `campaign_scheduler_worker_heartbeat_by_environment` for last success,
launches, deferred due rows and errors. Non-Email campaign scheduling is
rejected until the other channels have safe provider adapters.


## Owner/admin campaign approval gate

Every campaign must have a tenant-scoped approval record before it can be scheduled or launched. A campaign creator or authorized workspace member can submit a draft for review:

- `POST /v1/campaigns/{campaign_id}/submit-approval`
- `POST /v1/campaigns/{campaign_id}/approve` (owner/admin only)
- `POST /v1/campaigns/{campaign_id}/reject` (owner/admin only)
- `GET /v1/campaigns/{campaign_id}/approval-history`

The approval decision is protected by a Cassandra compare-and-set update so two admins cannot both decide the same pending request. A rejected campaign may be submitted again; an already-approved or already-pending request cannot be resubmitted. Rejection notes and approval actions are recorded in the tenant- and campaign-scoped append-only event table.

Both schedule and launch endpoints check the approval record. The UI disables queue/schedule actions until the campaign is approved. The launch endpoint independently enforces the gate; hiding a button is not relied on as a security control. Existing campaigns without an approval row are treated as `not_submitted` and must pass through the approval flow before further scheduling or dispatch.

Existing installations must apply `database/campaign_approvals.cql` before using Campaign Studio approval features. Fresh installations include both approval tables in `database/schema.cql`.

## Remaining provider and scheduling constraints

The approval workflow does not make an unimplemented channel safe. Resend Email remains the only installed campaign sender. WhatsApp, Telegram and SMS remain blocked until their provider-specific adapters satisfy documented idempotency, signed callback, opt-out and failure-recovery requirements. Workspace owners/admins can configure a tenant send window with an IANA timezone, local start/end time and allowed weekdays at `GET/PUT /v1/campaign-send-window`. Scheduling outside the window is deferred to the next allowed local opening. The due scheduler rechecks the policy at launch and updates the due index when a campaign arrives outside an allowed window. Manual launch is blocked outside the window with the next allowed UTC instant. Disabled by default. Apply `database/campaign_send_windows.cql` on existing installations.


## Provider queue and consent constraints

Campaign recipient dispatch is currently reserved in the tenant-scoped Cassandra dispatch/outbox tables and processed by the dedicated sender worker. Dispatch reservation uses conditional writes and recipient-level idempotency keys; transient provider failures use a bounded retry schedule. Resend webhooks are signature-verified and provider event IDs are deduplicated before the delivery state is applied. Complaint callbacks withdraw Email consent without overwriting a later explicit re-consent.

The current consent settings are explicit per channel and are checked both during audience preview and again immediately before dispatch. Complaint handling and customer-initiated unsubscribe are separate paths. VYTRON now has a signed tenant-scoped unsubscribe page and RFC 8058 one-click POST endpoint; live Resend account acceptance (including a real message header inspection and end-to-end unsubscribe test) remains required before production sender enablement. The general Kafka event bus is used elsewhere in the platform; the campaign sender's recipient dispatch queue is the Cassandra durable outbox, not a Kafka topic.

Rate limits, per-tenant throughput caps and provider-specific channel adapters must be accepted against the real provider contract before enabling external campaigns. WhatsApp, Telegram and SMS remain blocked. Do not enable campaign sender workers in production until Resend credentials, approved templates, signed webhook URLs/secrets, contact consent, provider idempotency behavior and operational retry/complaint handling have all been tested using the real tenant account.


## Signed Email unsubscribe and one-click processing

Campaign Email payloads now include a visible `/unsubscribe?token=...` confirmation page and the RFC 8058 `List-Unsubscribe` / `List-Unsubscribe-Post` headers. The header points directly to the public `POST /v1/campaign-unsubscribe?token=...` endpoint. GET requests only verify the link; the consent mutation happens only on a POST with the one-click form body. The confirmation page uses the same POST flow after the recipient explicitly confirms.

Tokens are HMAC-SHA256 signed with `VYTRON_UNSUBSCRIBE_SECRET` and contain only the tenant UUID, contact UUID, version and Email purpose. The key must be at least 32 characters and must be identical in the API and campaign sender worker. `VYTRON_PUBLIC_BASE_URL` must be a public HTTPS origin in production. Both settings are blank/placeholders in example env files and must be configured before Resend campaign sending; the adapter fails closed when either is absent or URLs are not HTTPS.

The endpoint uses the signed tenant/contact identity, verifies the contact within that tenant, and changes only the Email consent row to `withdrawn`. It is idempotent for already withdrawn/denied consent and returns a generic successful response for a deleted contact. No customer email, phone, recipient address or token payload is written to a new audit table. Unsubscribe tokens do not expire so recipients can use old emails; rotating the signing key invalidates old links. Store the key in the deployment secret manager and coordinate any rotation with the retention of previously sent emails.
