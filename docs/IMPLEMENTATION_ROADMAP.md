# VYTRON implementation completion plan

This plan covers the complete next feature set requested for VYTRON. Cassandra remains the operational source of truth. Redis is for ephemeral cache/locks, Kafka for durable asynchronous events, MinIO for media, and Ollama is the only AI inference provider in this scope. No PostgreSQL, MySQL, paid AI API fallback, provider dispatch simulation, or live deployment is introduced.

## Delivery sequence

### Phase 1 — Customer 360 production readiness
- [x] Tenant-scoped profile API and frontend.
- [x] Contact-to-inbox profile navigation.
- [x] Cassandra schema migration and fresh-install schema.
- [x] Tenant-scoped, repeatable backfill for linked deals, tasks and conversations.
- [x] Remove linked deal/task materialized rows when canonical records are deleted.
- [x] Add durable outbox writes and an idempotent index consumer.
- [x] Add periodic tenant-scoped canonical reconciliation with paging state, registry shards and worker heartbeat.
- [x] Add explicit legacy-tenant registration utility; no cluster-wide tenant scan.
- [x] Add Cassandra paging-state pagination for activity.
- [x] Define historical activity backfill policy (do not infer or fabricate past events; only import timestamped, attributable source events with provenance).
- [x] Add contact linking controls to existing deals/tasks and bulk association API/UI.

Acceptance: a repeatable backfill produces the same profile cards after multiple runs; no tenant can read another tenant's rows; partial secondary-index failure is repaired without duplicate cards or fabricated activity.

### Phase 2 — Campaign Studio
- [x] Tenant-scoped campaign drafts, audience preview, timezone-aware scheduling and pause.
- [x] Campaign draft/list/preview/schedule/pause/resume UI.
- [x] Explicitly block launch until dispatch is safe.
- [x] Add explicit consent records independently for WhatsApp, Telegram, Email and SMS.
- [x] Exclude non-consented contacts from campaign audience previews.
- [x] Add dynamic audience segments with tenant-scoped create/list/preview and campaign preview integration.
- [x] Add approved template eligibility validation and per-channel consent gating.
- [ ] Complete WhatsApp/Telegram provider adapters and live provider dispatch/callback acceptance.
- [x] Add tenant-scoped Cassandra dispatch/outbox reservations, recipient idempotency, bounded retries, Resend signature-verified delivery webhooks, callback deduplication and complaint-based Email consent withdrawal.
- [x] Add a signed tenant-scoped Email unsubscribe confirmation page, RFC 8058 one-click POST endpoint, visible unsubscribe link, and fail-closed Resend adapter checks.
- [ ] Decide whether a Kafka campaign dispatch topic is required and add tenant throughput/rate controls; validate unsubscribe and provider behavior with real sender accounts.
- [x] Add campaign resume controls and campaign delivery analytics.
- [x] Add tenant-scoped owner/admin campaign approval requests, compare-and-set decisions, immutable approval history and server-side schedule/launch gates.
- [x] Add configurable tenant sending windows with IANA timezone, weekday rules, schedule deferral and due-worker rechecks.

Acceptance: preview counts only eligible, consented recipients; a duplicate queue event cannot send twice; launch is enabled only when the selected provider and webhook are configured.

### Phase 3 — Workflow execution engine
- [x] Add Cassandra outbox and Kafka event publication.
- [x] Add a separate worker container and durable run/step state.
- [x] Implement create_task, add_tag, send_notification, wait and nested conditions.
- [x] Add bounded retries, idempotent task/notification actions and execution history.
- [x] Add user notification center for workflow-generated in-app notifications.
- [x] Add owner-only workflow run pause/resume/cancel/retry controls.
- [x] Add owner-facing dead-letter queue dashboard, scheduler lease and worker heartbeat status.
- [x] Emit supported domain events from contacts, inbox conversations and deal stage changes.
- [x] Add interval-based scheduled and task-overdue triggers with a lease-elected Cassandra scheduler.
- [x] Add user notification center for workflow-generated in-app notifications.
- [x] Add pause/resume/cancel controls and immutable published workflow version snapshots.

Acceptance: a worker restart resumes without silently losing a run; each step is idempotent; waits survive process restarts; failures are visible and retryable.

### Phase 4 — Local AI assistant
- [x] Local-only Ollama reply-suggestion API and inbox UI.
- [x] Add model health/configuration and configurable tenant-local model selection, restricted to models already installed on Ollama.
- [x] Add prompt-injection boundaries and bounded conversation context.
- [x] Add opt-in email/phone-like masking (enabled by default), metadata-only suggestion audit events and tenant-scoped response feedback.
- [x] Add on-demand local Customer 360 summaries and explicit opt-in knowledge retrieval from tenant-owned sources.
- [x] Ensure suggestions never send messages; the UI labels them as local drafts.

Acceptance: no customer content is sent to a remote inference endpoint; the UI identifies generated text as a suggestion and does not claim it was sent.

### Phase 5 — Analytics
- [x] Add an idempotent tenant/day event ledger.
- [x] Add a live analytics overview API and dashboard.
- [x] Add a tenant/day analytics rollup worker with conditional dirty-marker clearing and raw-ledger fallback.
- [x] Add tenant/day metrics for contacts, conversations, deals, tasks and campaigns.
- [x] Add actor-attributed agent workload activity counts, existing campaign delivery outcome analytics, and current CRM pipeline/won/lost deal-value snapshots grouped by currency (not accounting revenue).
- [x] Add date-range API and dashboard charts.
- [x] Add tenant-scoped CSV/XLSX/PDF exports, report-download history and configurable report artifact retention with expiry cleanup.
- [x] Replace illustrative dashboard metrics and activity with live API data or explicit empty states.

Acceptance: every displayed metric has a defined event source, timezone, aggregation window and reconciliation path; no sample values are presented as live results.

### Phase 6 — Integration and production verification
- [ ] Run all Cassandra migrations on a disposable staging cluster and test backup/restore.
- [ ] Test tenant isolation, pagination, concurrent updates, worker restarts and failure injection.
- [ ] Verify Kafka, Redis, MinIO and Ollama health and resource limits.
- [x] Implement tenant-scoped provider config references, approved-template/consent gates, Resend signed callbacks and complaint-based Email consent withdrawal in code.
- [ ] Verify real Resend credentials, signed webhook delivery, one-click unsubscribe and provider idempotency with a real sender account; complete live acceptance for WhatsApp/Telegram/SMS adapters before enabling those channels.
- [x] Run full backend tests, frontend production build and production image build in GitHub Actions (454 backend tests passed on the verified code head).
- [ ] Run external security scans, concurrency/failure-injection and production-scale load/failover tests.
- [x] Prepare production deployment runbook and document code rollback/Cassandra forward-fix strategy.
- [ ] Obtain operator/change-board approval and rehearse rollback on target HA topology.

## Current implemented scope

Customer 360 includes a tenant-scoped profile, contacts directory, inbox linking, channel consent controls, paged activity, a repeatable tenant backfill, and bulk link/unlink controls for existing deals and tasks. Historical activity is deliberately not fabricated; an attributable source import remains a future feature. Campaign Studio supports drafts, consent-filtered explicit-contact preview, owner/admin approval gates, schedule, pause and resume; the Resend Email sender remains opt-in and other channels stay blocked. Local Ollama reply suggestions are available and never send; owners/admins can inspect Ollama health and choose among locally installed models per workspace. Workspace owners/admins manage tenant-owned knowledge documents, and agents can explicitly opt in to bounded knowledge retrieval for reply drafts. Customer 360 profiles can generate transient summaries from tenant-owned relationship history with default email/phone masking and metadata-only audit. Email/phone-like masking is enabled by default (basic pattern masking, not complete anonymization), and suggestions have metadata-only audit/feedback records. The Kafka worker supports manual, domain, scheduled and task-overdue triggers, durable waits, a lease-elected scheduler, dead-letter requeueing, heartbeat/lease status and idempotent actions with in-app notifications. Analytics includes an idempotent tenant/day event ledger, conditional dirty markers, daily aggregate rollups, raw-ledger fallback for dirty days, tenant-scoped agent workload counts, campaign delivery outcomes, current CRM opportunity value by currency, and live 7/14/30-day reporting. CSV/XLSX/PDF exports and scheduled report artifact retention are implemented; delivery email and object storage still require live infrastructure acceptance. Provider dispatch outside Resend Email, configurable campaign send windows, advanced analytics semantics beyond actor-ID activity counts and current CRM deal-value snapshots, and live production certification remain pending. Customer 360 index outbox/reconciliation and the current dead-letter UI are implemented in the repository but still require failure-injection and live-cluster acceptance.

## Safety and rollout constraints

- Existing live VYTRON services are not modified by this work.
- Apply migrations to staging first and take a verified backup before production migration.
- Never run a broad Cassandra scan for a tenant profile; backfill requires an explicit tenant UUID.
- Do not enable campaign launch until consent, provider approvals, queue idempotency and delivery callbacks are implemented.
- Do not expose Ollama or Cassandra publicly. Use private networking and TLS/authentication for production.


## Production hardening additions

- [x] Production-only Compose profile with HTTPS ingress; application API/frontend ports are private.
- [x] Production startup guards for Cassandra NetworkTopologyStrategy RF>=3, Cassandra TLS/auth, LOCAL_QUORUM, Redis TLS, MinIO TLS, SMTP TLS, secure cookies, metrics authentication and explicit HTTPS CORS.
- [x] Shared TLS/auth connection policy for Cassandra and Kafka workers; production Kafka blocks PLAINTEXT.
- [x] Redis-backed shared rate limiting and authenticated low-cardinality Prometheus metrics.
- [x] MinIO object storage for archived reports with custom CA trust and retention deletion.
- [x] Short-lived access tokens, rotating opaque refresh credentials in HttpOnly cookies, logout/password revocation, route-aware RBAC and single-use invitations.
- [x] Production deployment, backup and restore-drill runbook plus per-node Cassandra snapshot and MinIO mirror scripts.
- [ ] Execute the production migrations on the target HA cluster and verify each DC/RF/repair operation.
- [ ] Complete off-site backup replication and a witnessed restore drill with recorded RPO/RTO.
- [ ] Install approved channel credentials/templates and validate signed callbacks and live test sends.
- [ ] Complete provider-specific shared Inbox outbound dispatch and media/attachment workflows.
- [ ] Run external TLS/firewall scans, load/failover testing and live alert routing.

Production hardening in the codebase is not a production deployment certification. The dev Compose schema remains SimpleStrategy RF=1 and must never be exposed publicly or used as the production keyspace.
