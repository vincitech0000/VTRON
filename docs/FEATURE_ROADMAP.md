# VYTRON Feature Roadmap

VYTRON is a multi-tenant customer engagement platform. Cassandra remains the operational source of truth; do not introduce SQL databases for application records. Existing WA@Inbox must be preserved while TG@Inbox and other channels are expanded.

## Delivered in this repository

- [x] Cassandra-backed conversation list, detail and message APIs.
- [x] Team Inbox interface at `/app/inbox`.
- [x] Conversation filters for open, pending and resolved states.
- [x] Conversation status and priority controls.
- [x] Assignee assignment using a workspace member UUID.
- [x] Internal team notes.
- [x] Clear outbound safety state: outbound messages are not sent until a channel provider adapter and delivery callbacks are configured.
- [x] VYTRON PNG hero and brand-lockup assets in `frontend/public/images/`.

## Next implementation phases

### 1. Customer 360
- Unified contact profile with conversations, deals, tasks, notes, tags, consent and activity history.
- Contact merge, duplicate detection, import/export and saved segments.
- Cassandra query tables designed around tenant + contact partitions; no full-table scans or `ALLOW FILTERING`.

### 2. Team collaboration and support
- Team membership, assignment queues, mentions and collision detection.
- SLA policies, first-response/resolution timers, escalation rules and business hours.
- Ticket queues, saved inbox views, internal notes and audit history.

### 3. AI workspace
- Local Ollama and self-hosted open-weight model support only; no paid-model fallback.
- Conversation summaries, suggested replies, intent and sentiment classification, knowledge-base retrieval and agent approval before sending.
- Tenant-isolated model settings, usage limits and prompt/audit records.

### 4. Automation engine
- Event-driven Kafka workers, branching, waits, retries, dead-letter handling and idempotency.
- Versioned workflow definitions and per-step execution logs.
- Trigger adapters for contacts, conversations, deals, tasks and campaigns.

### 5. Campaign studio
- Audience segments, channel-specific consent, templates, scheduling, throttling, unsubscribe handling and delivery analytics.
- WhatsApp, Telegram, email and SMS provider adapters with verified callbacks.
- Never infer consent on one channel from consent on another.

### 6. Reporting and integrations
- Agent/team performance, SLA compliance, funnel and campaign reports.
- API key scopes, webhook signatures, replay protection, delivery logs and integration health.
- Derived search/analytics indexes may use OpenSearch; Cassandra remains authoritative.

## Engineering and release gates

- Enforce tenant isolation and authorization in the backend, not only in the UI.
- Use idempotency keys for retried events and campaign dispatch.
- Keep provider credentials encrypted and out of logs.
- Add unit/integration tests and Cassandra schema changes with every backend feature.
- Do not report outbound delivery until the provider confirms it.
- Do not mark a module complete until its frontend, backend, persistence, permissions and tests are implemented.
