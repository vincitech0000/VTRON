# VYTRON

Multi-tenant customer engagement platform. Cassandra is the operational source of truth; no relational SQL database is used for application records.

## Implemented in this milestone
- FastAPI service and Cassandra 5 development environment.
- Tenant-scoped Cassandra tables for users, contacts, deals, tasks, campaigns, templates, tags, OTP challenges and audit events.
- First-owner bootstrap protected by an operator secret.
- PBKDF2-HMAC-SHA256 password hashing; short-lived HMAC-signed bearer tokens.
- Email OTP login with 10-minute expiry and a five-attempt limit. OTPs are stored as salted hashes and delivered through SMTP. Production Compose bundles Stalwart for self-hosted transport and mailboxes, including owner-scoped domain verification and mailbox provisioning through the JMAP management API.
- Tenant-scoped CRUD API for contacts, deals, tasks, campaigns, templates and tags.
- Cassandra-backed shared inbox: conversation creation/list/detail, status/priority/assignee updates, and chronological message history across WhatsApp, Telegram, email, SMS and webchat channels.
- Outbound message records are explicitly marked `not_dispatched` until an authorized channel provider adapter is configured; no fake delivery success.
- Owner-only audit feed and role checks on privileged operations.
- Owner-managed UPI QR payments: upload/replace a PNG, JPEG or WebP QR (2 MB max), configure UPI ID/payee/instructions, collect payment references, and manually verify or reject submissions.
- Local-only Ollama reply suggestions for Team Inbox; workspace owners/admins can check Ollama health and select from already-installed local models per tenant. The API rejects remote model hosts and never sends a suggestion.
- Tenant/day analytics event ledger, conditional dirty markers and daily rollup worker; dashboard reads clean rollups and falls back to the ledger for dirty days. CSV/XLSX/PDF exports and configurable report artifact retention are included.
- Campaign Studio API/UI for tenant-scoped drafts, reusable dynamic audience segments, consent-filtered campaign preview, timezone-aware scheduling and pause/resume. Launch queues approved, consented Email recipients through Resend's idempotent sender and verified webhook pipeline; WhatsApp, Telegram and SMS remain blocked until their provider-safe adapters are installed.
- Per-channel contact consent management for WhatsApp, Telegram, Email and SMS; one channel's consent is never inferred from another.
- Visual workflow builder at `/app/automations` backed by a Cassandra outbox, Kafka topic and separate worker container. Supported contact/inbox/deal triggers, create-task, add-tag, in-app notification, durable wait and nested condition steps, deterministic action IDs and bounded retries.

## Team Inbox UI
- Responsive `/app/inbox` interface backed by the existing tenant-scoped Cassandra inbox API.
- Conversation filters, channel/status/priority labels, message history, status and priority updates, assignee assignment by workspace member UUID, and team-only internal notes.
- Customer-facing message dispatch remains disabled until an official channel provider adapter and delivery webhook are configured; the UI labels this limitation rather than reporting false delivery.

## Local development
1. Copy `.env.example` to `.env`; generate two independent random secrets (at least 32 characters each).
2. Configure SMTP to enable email OTP.
3. Run `docker compose up --build`.
4. API docs: http://localhost:8000/docs
5. Health: `/health/live` and `/health/ready`.

Bootstrap first owner with POST `/v1/auth/bootstrap`:
```json
{"tenant_name":"Your workspace","email":"owner@example.com","display_name":"Workspace Owner","password":"a-long-unique-password","bootstrap_key":"the-VYTRON_BOOTSTRAP_KEY"}
```
Then POST `/v1/auth/login`, read the email OTP and POST `/v1/auth/verify-otp`. Use returned bearer token in `Authorization: Bearer <token>`.

CRUD resources: `/v1/contacts`, `/v1/deals`, `/v1/tasks`, `/v1/campaigns`, `/v1/templates`, `/v1/tags`, `/v1/task_templates`, `/v1/canned_replies`, `/v1/custom_fields`, `/v1/pipelines`, `/v1/automations`. JSON bodies use `{"data":{...}}`. Task templates support SLA minutes, checklist, dependency, notification, recurrence, trigger and approval metadata. Workflow execution is handled by the separate Kafka worker; supported triggers/actions and operational limits are documented in `docs/WORKFLOW_ENGINE.md`.

UPI payment API: Owner `PUT/GET/DELETE /v1/billing/upi/settings`, authenticated QR image `GET /v1/billing/upi/qr`, authenticated payment creation/list `POST/GET /v1/billing/payments`, payer UTR submission `POST /v1/billing/payments/{id}/submit-reference`, and Owner review `POST /v1/billing/payments/{id}/review`. QR images are stored in Cassandra as bounded blobs and are private to the tenant. Payment status changes to `verified` only after an Owner manually confirms receipt; no bank/UPI network verification is implemented. Frontend: `/app/billing` (requires a bearer token stored in `localStorage` as `vytron_token`; set `NEXT_PUBLIC_API_BASE_URL` to the API origin when not using localhost).

Inbox API: `GET/POST /v1/inbox/conversations`, `GET/PATCH /v1/inbox/conversations/{id}`, `GET/POST /v1/inbox/conversations/{id}/messages`. Conversation list queries use a `bucket=YYYY-MM` month and optional `status` filter. Message history is partitioned by tenant and conversation. Provider delivery, inbound webhooks and attachments are not yet connected.

## Production readiness boundary
The repository includes both a single-host production Compose profile and a multi-node K3s production bundle. The selected production architecture is K3s: API/frontend replicas and background workers run on the Ubuntu cluster, Stalwart runs as a persistent StatefulSet behind a dedicated L4 LoadBalancer for SMTP, IMAPS and Web/JMAP, and the Windows GPU host remains outside K3s for private Ollama inference. The K3s bundle includes non-root application pods, HTTPS ingress, Cassandra/Kafka TLS clients, Redis/MinIO integrations, rate limiting, authenticated metrics, refresh-session revocation, route-aware RBAC, invitations, Customer 360 outbox/reconciliation, workflow scheduler/dead letters, and backup/restore tooling. CI verifies backend tests, frontend production build, K3s manifest security checks and production image builds. This is not a live deployment certification: the target Cassandra/Kafka/Redis/MinIO infrastructure, DNS/TLS, SMTP account, secrets, backup replication and restore drill must be configured and tested on the production environment. Resend Email campaign dispatch is implemented behind explicit tenant configuration and an opt-in sender worker. WhatsApp/Telegram/SMS provider dispatch remains fail-closed pending approved provider integrations and safe idempotency. Dev Compose uses SimpleStrategy/RF=1; never expose it publicly or use it for production records.

## VYTRON brand assets

![VYTRON product hero](frontend/public/images/vytron-hero.png)

![VYTRON brand lockup](frontend/public/images/vytron-brand-lockup.png)

The PNG assets are also served by the Next.js frontend at `/app/images/vytron-hero.png` and `/app/images/vytron-brand-lockup.png`.


Campaign Studio: `/app/campaigns` supports draft creation, dynamic audience segments, consent-filtered preview of up to 500 recipients, owner/admin approval with immutable decision history, workspace send windows (IANA timezone, selected weekdays, local start/end), scheduling with next-window deferral, pause/resume and tenant-scoped delivery reports at `GET /v1/campaigns/{campaign_id}/report`. Delivery reports summarize queued/sending/sent/delivered/failed/suppressed dispatches and recorded attempts (up to 5,000 dispatch rows). Email campaign launch is available through an opt-in Resend sender when the tenant has an approved Email template, explicit recipient consent, a tenant-bound Resend secret and a configured signed webhook. The durable Cassandra outbox, callback deduplication, delivery-state worker, capped retry scheduling and owner-managed tenant-scoped provider configuration are implemented. SMTP is not used for automatic retry-safe campaigns. WhatsApp/Telegram/SMS dispatch remains blocked until their provider idempotency and callback adapters are installed. A tenant-bound environment-variable resolver is available for explicit `env://<tenant-uuid>/<alias>` references. See `docs/CAMPAIGN_DISPATCH.md` and apply the campaign migrations in order before testing against an existing Cassandra installation.

Local AI: set `OLLAMA_BASE_URL=http://host.docker.internal:11434` and `OLLAMA_MODEL=qwen2.5:7b` for Docker Desktop with Ollama running on the Windows host. Workspace owners/admins can select an installed local model. Team Inbox supports default-on email/phone-pattern masking, metadata-only reply feedback, and explicit opt-in retrieval from tenant knowledge documents managed at `/app/knowledge`. Customer 360 profiles support on-demand transient summaries. All inference uses the configured local Ollama instance; summary text is not stored or sent automatically. Apply `database/ai_preferences.cql` to existing installations. See `docs/LOCAL_AI.md`.


Analytics: `GET /v1/analytics/overview?days=7` returns tenant-scoped daily event counts for contacts, deals, tasks, inbox conversations/messages and campaigns. The dashboard is available from Reports at `/app/analytics`. Historical events before instrumentation are not inferred. Existing installations must apply `database/analytics.cql` before using analytics and start the `analytics-rollup-worker` container. See `docs/ANALYTICS.md` for rollup semantics and operations.


Workflow run operations: workspace owners can pause, resume, cancel and retry runs from `/app/automations`. Published workflow versions are snapshotted in Cassandra; existing installations must apply the updated `database/workflows.cql` and unpublish/republish existing workflows once to create their first snapshot. Run controls take effect between worker steps and cannot roll back an action already completed.\n\nNotifications: `/app/notifications` lists workflow-generated in-app notifications and allows users to mark them read. API: `GET /v1/notifications` and `POST /v1/notifications/{notification_id}/read`.

Consent API: `GET /v1/contacts/{contact_id}/consent` and `PUT /v1/contacts/{contact_id}/consent` with `{channel,status,source}`. Status is `granted`, `denied`, `withdrawn` or `unknown`. Existing installations must apply `database/consent.cql`. Campaign previews include only contacts with explicit `granted` consent for the selected channel.


## Existing Cassandra migrations

Apply these migrations to an existing installation, one time each, after taking a verified backup and validating on staging:

- `database/customer360.cql` — Customer 360 indexes and optional task contact association.
- `database/analytics.cql` — analytics event ledger.
- `database/consent.cql` — per-channel contact consent.
- `database/workflows.cql` — workflow state, delayed wait queue, notifications, trigger mapping and outbox.

Fresh installations receive these tables from `database/schema.cql`. The Customer 360 backfill procedure is in `docs/CUSTOMER_360.md`; the Kafka worker setup is in `docs/WORKFLOW_ENGINE.md`.

Campaign dispatch migrations for existing installations: apply `database/campaign_dispatch.cql`, `database/campaign_dispatch_queue.cql`, `database/campaign_delivery_state.cql`, `database/campaign_retry_leases.cql`, `database/campaign_provider_config.cql`, `database/campaign_provider_idempotency_windows.cql`, `database/campaign_delivery_reconciliation.cql`, `database/campaign_delivery_replay.cql`, `database/campaign_delivery_analytics.cql` and `database/campaign_schedule.cql` and `database/campaign_template_subject.cql` after a verified backup and staging validation. Fresh installs receive the corresponding tables from `database/schema.cql`. The delivery worker relays the Cassandra outbox to Kafka and applies signed Resend callbacks; the optional campaign sender submits only Resend Email through provider-side idempotency and the retry expiry guard. Campaign launch queues only approved, consented Email recipients; WhatsApp, Telegram and SMS remain fail-closed until safe provider-specific adapters are implemented. Provider settings are owner-only at `GET /v1/campaign-providers`, `PUT /v1/campaign-providers/{channel}` and `DELETE /v1/campaign-providers/{channel}`; only external secret references are stored. See `docs/CAMPAIGN_DISPATCH.md` for the Resend onboarding and callback procedures.


Campaign sender preflight revalidates active campaign state, dispatch ownership, channel consent, approved templates, tenant provider configuration and recipient routing. Resend is the only enabled campaign sender with provider-side idempotency. SMTP is not eligible for automatic retry-safe sending.


## Stalwart mail hosting

- Development: optional Docker Compose Stalwart mail service under profile `mail`. Production: Stalwart is bundled in `docker-compose.production.yml`, with Caddy web/JMAP routing, SMTP/IMAPS listeners, persistent storage and a private DNS alias. See `docs/STALWART_SELF_HOSTED_DEPLOYMENT.md`.
- Owner APIs: `GET/POST /v1/mail/domains`, `POST /v1/mail/domains/{domain}/verify`, `GET/POST /v1/mailboxes`, and `PUT /v1/mailboxes/{mailbox_id}/password`.
- Domains must prove ownership through a DNS TXT challenge before a Stalwart domain is provisioned. Global Cassandra claims prevent two tenants from registering the same domain or mailbox address.
- Stalwart v0.16+ management is integrated through JMAP at `/jmap/`, using a dedicated server-side API key. Mailbox passwords are sent over verified HTTPS and are never stored in VYTRON Cassandra.
- Apply `database/stalwart_mail_admin.cql` to existing installations after a verified backup. Fresh installations include the tables in `database/schema.cql`.
- Domain/mailbox deletion and the tenant-facing mailbox UI are not part of this backend provisioning increment. See `docs/STALWART_MAIL_ADMIN.md` for the API and security model and `docs/EMAIL_STALWART.md` for Docker, DNS and transport setup. Production Stalwart is bundled; the live mail hostname, DNS, TLS and SMTP account still require deployment configuration in `docs/STALWART_SELF_HOSTED_DEPLOYMENT.md`.


## VYTRON Mail workspace

- Owner-only Stalwart JMAP webmail client at `/app/mail`: mailbox sign-in, folders, unread counts, message search, plain-text message reading, mark read/unread, flag, move to Trash, compose/send, attachment upload/download and live JMAP EventSource mailbox synchronization.
- Mailbox login uses the mailbox's own Stalwart credentials, not the VYTRON account password. The API keeps them only inside a short-lived Fernet-encrypted HttpOnly cookie. Every mail API call also checks the VYTRON bearer token and current tenant mailbox mapping.
- Generate `VYTRON_MAIL_SESSION_KEY` with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. Set `VYTRON_MAIL_COOKIE_SECURE=true` under HTTPS; use false only for local HTTP development.
- Existing Docker installs: after pulling latest main, back up Cassandra and run `docker compose up --force-recreate --no-deps schema-init` to apply the idempotent consolidated schema. New mail client endpoints require no additional Cassandra tables.
- See `docs/VYTRON_MAIL_CLIENT.md`, `docs/STALWART_MAIL_ADMIN.md` and `docs/EMAIL_STALWART.md`. Live external Stalwart/DNS/mail delivery still requires deployment-level configuration and acceptance tests.


## Hosted email in Team Inbox

- Stalwart Inbox and Sent mail are synchronized into the existing `email` channel in Team Inbox. JMAP Thread IDs map to one VYTRON conversation; JMAP Email IDs provide idempotent message imports.
- Each mailbox receives a separate read-only Stalwart API key, limited to JMAP mailbox/email get/query/changes permissions. VYTRON encrypts the one-time API key secret with `VYTRON_MAIL_SYNC_KEY`; it does not persist mailbox passwords for background sync.
- New mailboxes enable shared Inbox sync during provisioning. Existing mailboxes can be enabled from Mail hosting settings or `POST /v1/mailboxes/{mailbox_id}/enable-inbox-sync`.
- The single-replica `email-inbox-sync-worker` polls Stalwart JMAP changes. Team Inbox has a manual `Sync email` action at `POST /v1/inbox/email/sync`. Replies sent from the separate `/app/mail` workspace are imported from Sent into the same shared conversation.
- Apply `database/mail_shared_inbox_sync.cql` as part of the combined `database/schema.cql` (or standalone alongside `database/stalwart_mail_admin.cql`). Configure a dedicated Fernet key shared by API and worker. See `docs/SHARED_EMAIL_INBOX.md`.


## Production deployment

Production deployment configuration is maintained separately from the development stack:

- `docker-compose.production.yml` runs the app behind Caddy; only HTTPS ingress is published.
- `docs/PRODUCTION_RUNBOOK.md` contains infrastructure requirements, schema rollout, provider onboarding, backup and restore procedures.
- `.env.production.example` is the non-secret environment template.
- `database/production_keyspace.cql` sets NetworkTopologyStrategy RF=3 after the operator replaces the DC name with the actual datacenter name.
- `ops/backup/` provides node-local Cassandra snapshot and MinIO copy/checksum utilities.

The development `docker-compose.yml` remains RF=1 and is not an upgrade target for production data.


### Live production preflight

Before opening public traffic, run `docker compose --env-file .env -f docker-compose.production.yml run --rm api python -m app.production_preflight`. It checks live Cassandra connectivity and per-DC RF, Kafka TLS metadata, Redis TLS/PING, MinIO bucket availability and SMTP authenticated TLS without sending email or publishing messages. See `docs/PRODUCTION_RUNBOOK.md` for datacenter placement and rollout requirements.
