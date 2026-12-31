-- Development schema. Production: NetworkTopologyStrategy, RF=3 per DC,
-- authenticated Cassandra, TLS, LOCAL_QUORUM, backups and repair procedures.
CREATE KEYSPACE IF NOT EXISTS vytron
WITH replication = {'class': 'SimpleStrategy', 'replication_factor': 1};
CREATE TABLE IF NOT EXISTS vytron.tenants_by_id (tenant_id uuid PRIMARY KEY, name text, status text, created_at timestamp);
CREATE TABLE IF NOT EXISTS vytron.users_by_tenant (tenant_id uuid, user_id uuid, email text, display_name text, role text, password_hash text, status text, created_at timestamp, PRIMARY KEY ((tenant_id), user_id));
CREATE TABLE IF NOT EXISTS vytron.users_by_email (email text PRIMARY KEY, tenant_id uuid, user_id uuid, status text);
CREATE TABLE IF NOT EXISTS vytron.contacts_by_tenant (tenant_id uuid, contact_id uuid, full_name text, email text, phone text, status text, tags set<text>, custom_fields text, created_at timestamp, updated_at timestamp, PRIMARY KEY ((tenant_id), contact_id));
CREATE TABLE IF NOT EXISTS vytron.deals_by_tenant (tenant_id uuid, deal_id uuid, title text, contact_id uuid, pipeline text, stage text, value decimal, currency text, status text, created_at timestamp, updated_at timestamp, PRIMARY KEY ((tenant_id), deal_id));
CREATE TABLE IF NOT EXISTS vytron.tasks_by_tenant (tenant_id uuid, task_id uuid, title text, description text, contact_id uuid, assignee_id uuid, due_at timestamp, priority text, status text, created_at timestamp, updated_at timestamp, PRIMARY KEY ((tenant_id), task_id));
CREATE TABLE IF NOT EXISTS vytron.campaigns_by_tenant (tenant_id uuid, campaign_id uuid, name text, channel text, status text, audience_json text, content_json text, scheduled_at timestamp, created_at timestamp, updated_at timestamp, PRIMARY KEY ((tenant_id), campaign_id));
CREATE TABLE IF NOT EXISTS vytron.templates_by_tenant (tenant_id uuid, template_id uuid, name text, channel text, category text, subject text, body text, status text, created_at timestamp, updated_at timestamp, PRIMARY KEY ((tenant_id), template_id));
CREATE TABLE IF NOT EXISTS vytron.tags_by_tenant (tenant_id uuid, tag_id uuid, name text, color text, created_at timestamp, PRIMARY KEY ((tenant_id), tag_id));
CREATE TABLE IF NOT EXISTS vytron.otp_challenges_by_email (email text, challenge_id uuid, tenant_id uuid, user_id uuid, code_hash text, expires_at timestamp, attempts int, consumed boolean, PRIMARY KEY ((email), challenge_id));
CREATE TABLE IF NOT EXISTS vytron.audit_by_tenant (tenant_id uuid, event_day date, occurred_at timestamp, actor_id uuid, action text, resource_type text, resource_id uuid, details text, PRIMARY KEY ((tenant_id, event_day), occurred_at, resource_id)) WITH CLUSTERING ORDER BY (occurred_at DESC);

-- Inbox conversation and message query tables.
CREATE TABLE IF NOT EXISTS vytron.conversations_by_tenant (tenant_id uuid, inbox_bucket text, updated_at timestamp, conversation_id uuid, channel text, status text, priority text, contact_id uuid, external_contact_id text, subject text, last_message_preview text, created_at timestamp, PRIMARY KEY ((tenant_id, inbox_bucket), updated_at, conversation_id)) WITH CLUSTERING ORDER BY (updated_at DESC);
CREATE TABLE IF NOT EXISTS vytron.conversations_by_status (tenant_id uuid, status text, inbox_bucket text, updated_at timestamp, conversation_id uuid, channel text, priority text, contact_id uuid, external_contact_id text, subject text, last_message_preview text, created_at timestamp, PRIMARY KEY ((tenant_id, status, inbox_bucket), updated_at, conversation_id)) WITH CLUSTERING ORDER BY (updated_at DESC);
CREATE TABLE IF NOT EXISTS vytron.conversations_by_id (tenant_id uuid, conversation_id uuid, inbox_bucket text, updated_at timestamp, channel text, status text, priority text, contact_id uuid, external_contact_id text, subject text, last_message_preview text, assignee_id uuid, created_at timestamp, PRIMARY KEY ((tenant_id), conversation_id));
CREATE TABLE IF NOT EXISTS vytron.messages_by_conversation (tenant_id uuid, conversation_id uuid, message_id timeuuid, direction text, content text, message_type text, provider_message_id text, delivery_status text, metadata text, created_at timestamp, actor_id uuid, PRIMARY KEY ((tenant_id, conversation_id), message_id)) WITH CLUSTERING ORDER BY (message_id DESC);

-- Extended workspace configuration and reusable workflow records.
CREATE TABLE IF NOT EXISTS vytron.task_templates_by_tenant (tenant_id uuid, task_template_id uuid, name text, category text, description text, priority text, default_assignee_id uuid, due_in_minutes int, checklist_json text, dependencies_json text, notifications_json text, recurrence_json text, trigger_config_json text, approval_required boolean, metadata_json text, created_at timestamp, updated_at timestamp, PRIMARY KEY ((tenant_id), task_template_id));
CREATE TABLE IF NOT EXISTS vytron.canned_replies_by_tenant (tenant_id uuid, reply_id uuid, title text, body text, shortcut text, category text, created_at timestamp, updated_at timestamp, PRIMARY KEY ((tenant_id), reply_id));
CREATE TABLE IF NOT EXISTS vytron.custom_fields_by_tenant (tenant_id uuid, field_id uuid, name text, field_type text, required boolean, options_json text, visibility text, created_at timestamp, updated_at timestamp, PRIMARY KEY ((tenant_id), field_id));
CREATE TABLE IF NOT EXISTS vytron.pipelines_by_tenant (tenant_id uuid, pipeline_id uuid, name text, stages_json text, is_default boolean, created_at timestamp, updated_at timestamp, PRIMARY KEY ((tenant_id), pipeline_id));
CREATE TABLE IF NOT EXISTS vytron.automations_by_tenant (tenant_id uuid, automation_id uuid, name text, trigger_type text, trigger_config_json text, conditions_json text, actions_json text, status text, created_at timestamp, updated_at timestamp, PRIMARY KEY ((tenant_id), automation_id));

-- Email-verified signup challenges. Payload contains pending account data only until verified.
CREATE TABLE IF NOT EXISTS vytron.signup_challenges_by_email (email text, challenge_id uuid, code_hash text, payload_json text, expires_at timestamp, attempts int, consumed boolean, created_at timestamp, PRIMARY KEY ((email), challenge_id));

-- Workflow definitions and execution history.
CREATE TABLE IF NOT EXISTS vytron.workflows_by_tenant (tenant_id uuid, workflow_id uuid, name text, description text, status text, trigger_type text, trigger_config_json text, steps_json text, version int, created_at timestamp, updated_at timestamp, PRIMARY KEY ((tenant_id), workflow_id));
CREATE TABLE IF NOT EXISTS vytron.workflow_runs_by_workflow (tenant_id uuid, workflow_id uuid, run_id timeuuid, status text, trigger_source text, payload_json text, workflow_version int, started_at timestamp, finished_at timestamp, error_text text, PRIMARY KEY ((tenant_id, workflow_id), run_id)) WITH CLUSTERING ORDER BY (run_id DESC);

-- Owner-managed UPI QR and manual payment submissions.
CREATE TABLE IF NOT EXISTS vytron.upi_settings_by_tenant (tenant_id uuid PRIMARY KEY, upi_id text, payee_name text, instructions text, qr_image blob, qr_mime text, updated_at timestamp);
CREATE TABLE IF NOT EXISTS vytron.payments_by_tenant (tenant_id uuid, payment_id uuid, amount decimal, currency text, description text, status text, utr text, payer_name text, review_note text, created_by uuid, created_at timestamp, updated_at timestamp, PRIMARY KEY ((tenant_id), payment_id));


-- Customer 360 denormalized query tables. Canonical rows remain in the *_by_tenant tables.
CREATE TABLE IF NOT EXISTS vytron.deals_by_contact (tenant_id uuid, contact_id uuid, updated_at timestamp, deal_id uuid, title text, pipeline text, stage text, value decimal, currency text, status text, PRIMARY KEY ((tenant_id, contact_id), updated_at, deal_id)) WITH CLUSTERING ORDER BY (updated_at DESC);
CREATE TABLE IF NOT EXISTS vytron.tasks_by_contact (tenant_id uuid, contact_id uuid, updated_at timestamp, task_id uuid, title text, assignee_id uuid, due_at timestamp, priority text, status text, PRIMARY KEY ((tenant_id, contact_id), updated_at, task_id)) WITH CLUSTERING ORDER BY (updated_at DESC);
CREATE TABLE IF NOT EXISTS vytron.conversations_by_contact (tenant_id uuid, contact_id uuid, updated_at timestamp, conversation_id uuid, channel text, status text, priority text, subject text, last_message_preview text, PRIMARY KEY ((tenant_id, contact_id), updated_at, conversation_id)) WITH CLUSTERING ORDER BY (updated_at DESC);
CREATE TABLE IF NOT EXISTS vytron.customer_activity_by_contact (tenant_id uuid, contact_id uuid, event_id timeuuid, occurred_at timestamp, event_type text, title text, description text, resource_type text, resource_id uuid, actor_id uuid, PRIMARY KEY ((tenant_id, contact_id), event_id)) WITH CLUSTERING ORDER BY (event_id DESC);


-- Tenant/month-partitioned customer lifecycle facts for funnels, cohorts and segments.
CREATE TABLE IF NOT EXISTS vytron.customer_lifecycle_events_by_tenant_month (
  tenant_id uuid, event_month date, event_type text, event_id uuid,
  occurred_at timestamp, contact_id uuid, cohort_month date,
  resource_type text, resource_id uuid, segment_ids set<uuid>,
  PRIMARY KEY ((tenant_id, event_month, event_type), event_id)
);


-- Idempotent tenant/day analytics event ledger; event IDs are deterministic UUIDs.
CREATE TABLE IF NOT EXISTS vytron.analytics_events_by_tenant_day (
  tenant_id uuid, metric_day date, metric text, event_id uuid,
  event_type text, resource_type text, resource_id uuid,
  occurred_at timestamp, actor_id uuid,
  PRIMARY KEY ((tenant_id, metric_day, metric), event_id)
);


-- Idempotent delivery-state transitions for campaign analytics.
CREATE TABLE IF NOT EXISTS vytron.campaign_delivery_analytics_by_tenant_day (
  tenant_id uuid, metric_day date, channel text, occurred_at timestamp,
  event_id uuid, campaign_id uuid, dispatch_id uuid, event_type text,
  outcome text, reason_code text,
  PRIMARY KEY ((tenant_id, metric_day, channel), occurred_at, event_id)
) WITH CLUSTERING ORDER BY (occurred_at DESC, event_id ASC);


-- Explicit channel-specific marketing consent; no cross-channel inference.
CREATE TABLE IF NOT EXISTS vytron.contact_channel_consent_by_contact (
  tenant_id uuid, contact_id uuid, channel text, consent_status text,
  source text, captured_at timestamp, revoked_at timestamp, updated_at timestamp,
  PRIMARY KEY ((tenant_id, contact_id), channel)
);


-- Durable workflow execution state, delayed resumes and in-app notifications.
CREATE TABLE IF NOT EXISTS vytron.workflow_run_state_by_id (
  tenant_id uuid, run_id timeuuid, workflow_id uuid, steps_json text,
  payload_json text, actor_id uuid, step_index int, status text,
  attempts int, updated_at timestamp, error_text text,
  PRIMARY KEY ((tenant_id, run_id))
);
CREATE TABLE IF NOT EXISTS vytron.workflow_waits_by_shard (
  shard int, due_at timestamp, run_id timeuuid, tenant_id uuid,
  workflow_id uuid, PRIMARY KEY ((shard), due_at, run_id)
) WITH CLUSTERING ORDER BY (due_at ASC);
CREATE TABLE IF NOT EXISTS vytron.notifications_by_tenant (
  tenant_id uuid, user_id uuid, created_at timestamp, notification_id uuid,
  title text, body text, read_at timestamp,
  PRIMARY KEY ((tenant_id, user_id), created_at, notification_id)
) WITH CLUSTERING ORDER BY (created_at DESC);


-- Stable mapping from one domain event to each matching workflow run.
CREATE TABLE IF NOT EXISTS vytron.workflow_trigger_runs_by_event (
  tenant_id uuid, event_id uuid, workflow_id uuid, run_id timeuuid,
  status text, created_at timestamp,
  PRIMARY KEY ((tenant_id, event_id), workflow_id)
);


-- Cassandra outbox is the durable bridge between domain writes and Kafka.
CREATE TABLE IF NOT EXISTS vytron.workflow_outbox_by_shard (
  shard int, created_at timestamp, event_id uuid, payload_json text,
  PRIMARY KEY ((shard), created_at, event_id)
) WITH CLUSTERING ORDER BY (created_at ASC);

CREATE TABLE IF NOT EXISTS vytron.notifications_by_id (
  tenant_id uuid, user_id uuid, notification_id uuid, created_at timestamp,
  title text, body text, read_at timestamp,
  PRIMARY KEY ((tenant_id, user_id), notification_id)
);


-- Saved dynamic campaign audiences. Definitions are tenant-scoped and evaluated against contacts_by_tenant.
CREATE TABLE IF NOT EXISTS vytron.segments_by_tenant (
  tenant_id uuid, segment_id uuid, name text, definition_json text,
  created_at timestamp, updated_at timestamp,
  PRIMARY KEY ((tenant_id), segment_id)
);


-- Immutable workflow definition snapshots.
CREATE TABLE IF NOT EXISTS vytron.workflow_versions_by_tenant (
  tenant_id uuid, workflow_id uuid, version int, snapshot_json text, published_at timestamp,
  PRIMARY KEY ((tenant_id, workflow_id), version)
);

-- Provider-neutral campaign dispatch ledger. See database/campaign_dispatch.cql.
CREATE TABLE IF NOT EXISTS vytron.campaign_dispatch_by_campaign (
  tenant_id uuid, campaign_id uuid, dispatch_id uuid, contact_id uuid,
  channel text, idempotency_key text, status text, attempt_count int,
  provider text, provider_message_id text, last_error text,
  queued_at timestamp, updated_at timestamp, sent_at timestamp,
  delivered_at timestamp, failed_at timestamp, suppressed_at timestamp,
  PRIMARY KEY ((tenant_id, campaign_id), dispatch_id)
);
CREATE TABLE IF NOT EXISTS vytron.campaign_dispatch_by_id (
  tenant_id uuid, dispatch_id uuid, campaign_id uuid, contact_id uuid,
  channel text, idempotency_key text, status text, attempt_count int,
  provider text, provider_message_id text, last_error text,
  queued_at timestamp, updated_at timestamp, sent_at timestamp,
  delivered_at timestamp, failed_at timestamp, suppressed_at timestamp,
  PRIMARY KEY ((tenant_id), dispatch_id)
);
CREATE TABLE IF NOT EXISTS vytron.campaign_dispatch_idempotency (
  tenant_id uuid, idempotency_key text, dispatch_id uuid,
  campaign_id uuid, contact_id uuid, created_at timestamp,
  PRIMARY KEY ((tenant_id), idempotency_key)
);
CREATE TABLE IF NOT EXISTS vytron.campaign_delivery_events_by_dispatch (
  tenant_id uuid, dispatch_id uuid, event_id timeuuid, event_type text,
  provider text, provider_event_id text, payload_json text, occurred_at timestamp,
  PRIMARY KEY ((tenant_id, dispatch_id), event_id)
) WITH CLUSTERING ORDER BY (event_id DESC);
CREATE TABLE IF NOT EXISTS vytron.campaign_dispatch_outbox_by_shard (
  shard int, created_at timestamp, event_id uuid, tenant_id uuid,
  campaign_id uuid, dispatch_id uuid, payload_json text,
  PRIMARY KEY ((shard), created_at, event_id)
) WITH CLUSTERING ORDER BY (created_at ASC);

-- Sharded idempotency reservations. Keep this partition key aligned with the
-- outbox table so a conditional batch can append both atomically.
CREATE TABLE IF NOT EXISTS vytron.campaign_dispatch_idempotency_by_shard (
  shard int, tenant_id uuid, campaign_id uuid, idempotency_key text,
  dispatch_id uuid, created_at timestamp,
  PRIMARY KEY ((shard), tenant_id, campaign_id, idempotency_key)
);

-- Verified provider callbacks are deduplicated and appended to the shared
-- outbox in one conditional batch using the same shard partition key.
CREATE TABLE IF NOT EXISTS vytron.campaign_webhook_events_by_shard (
  shard int, tenant_id uuid, provider text, provider_event_id text,
  provider_message_id text, event_type text, occurred_at timestamp,
  received_at timestamp, payload_json text,
  PRIMARY KEY ((shard), tenant_id, provider, provider_event_id)
);

-- Provider message correlation and replay-safe delivery event processing.
CREATE TABLE IF NOT EXISTS vytron.provider_message_dispatch_by_provider (
  tenant_id uuid, provider text, provider_message_id text,
  dispatch_id uuid, campaign_id uuid, created_at timestamp,
  PRIMARY KEY ((tenant_id, provider), provider_message_id)
);
CREATE TABLE IF NOT EXISTS vytron.campaign_delivery_event_processing_by_dispatch (
  tenant_id uuid, dispatch_id uuid, provider_event_id text,
  provider text, event_type text, occurred_at timestamp, received_at timestamp,
  processed boolean, terminal boolean, attempts int, last_error text,
  payload_json text, replay_count int, last_replayed_at timestamp,
  PRIMARY KEY ((tenant_id, dispatch_id), provider_event_id)
);

CREATE TABLE IF NOT EXISTS vytron.campaign_delivery_event_claims_by_dispatch (
  tenant_id uuid, dispatch_id uuid, provider_event_id text,
  worker_id text, lease_token uuid, lease_until timestamp, claimed_at timestamp,
  attempts int,
  PRIMARY KEY ((tenant_id, dispatch_id), provider_event_id)
);

-- Due-time index for capped exponential retries of transient provider failures.


-- Durable owner-requested callback replay commands and operator audit history.
CREATE TABLE IF NOT EXISTS vytron.campaign_delivery_replay_requests_by_shard (
  shard int, replay_id timeuuid, tenant_id uuid, campaign_id uuid, dispatch_id uuid,
  provider_event_id text, payload_json text, requested_by uuid, reason text,
  requested_at timestamp, worker_id text, lease_token uuid, lease_until timestamp,
  attempts int, last_error text,
  PRIMARY KEY ((shard), replay_id)
) WITH CLUSTERING ORDER BY (replay_id ASC);

CREATE TABLE IF NOT EXISTS vytron.campaign_delivery_replay_history_by_dispatch (
  tenant_id uuid, dispatch_id uuid, replay_id timeuuid, provider_event_id text,
  requested_by uuid, reason text, requested_at timestamp, status text,
  completed_at timestamp, outcome text, last_error text,
  PRIMARY KEY ((tenant_id, dispatch_id), replay_id)
) WITH CLUSTERING ORDER BY (replay_id DESC);

CREATE TABLE IF NOT EXISTS vytron.campaign_dispatch_retry_by_shard (
  shard int, due_at timestamp, tenant_id uuid, campaign_id uuid,
  dispatch_id uuid, attempt_count int, error_code text, created_at timestamp,
  PRIMARY KEY ((shard), due_at, tenant_id, dispatch_id)
) WITH CLUSTERING ORDER BY (due_at ASC);


-- Owner-managed tenant-scoped campaign provider settings. Store references only,
-- never raw provider credentials or tokens.
CREATE TABLE IF NOT EXISTS vytron.campaign_provider_config_by_tenant (
  tenant_id uuid, channel text, provider text, credential_ref text,
  enabled boolean, updated_by uuid, updated_at timestamp,
  PRIMARY KEY ((tenant_id), channel)
);


-- Lease ownership for due retry rows. Shares the retry shard partition.
CREATE TABLE IF NOT EXISTS vytron.campaign_dispatch_retry_claims_by_shard (
  shard int, due_at timestamp, tenant_id uuid, dispatch_id uuid,
  worker_id text, lease_until timestamp, claimed_at timestamp,
  PRIMARY KEY ((shard), due_at, tenant_id, dispatch_id)
);

-- Lease ownership for ordinary queued outbound dispatches.
CREATE TABLE IF NOT EXISTS vytron.campaign_dispatch_send_claims_by_shard (
  shard int, tenant_id uuid, dispatch_id uuid,
  worker_id text, lease_token uuid, lease_until timestamp, claimed_at timestamp,
  PRIMARY KEY ((shard), tenant_id, dispatch_id)
);

-- First provider-idempotency attempt and bounded replay window per dispatch.
CREATE TABLE IF NOT EXISTS vytron.campaign_provider_idempotency_windows_by_dispatch (
  tenant_id uuid, dispatch_id uuid, provider text, idempotency_key text,
  first_attempt_at timestamp, window_seconds int,
  PRIMARY KEY ((tenant_id, dispatch_id))
);


-- Owner-managed analytics dashboard layout.
CREATE TABLE IF NOT EXISTS vytron.analytics_dashboard_preferences_by_tenant (
  tenant_id uuid PRIMARY KEY, widgets_json text, default_days int, updated_by uuid, updated_at timestamp
);


-- Owner-configured scheduled analytics report delivery.
CREATE TABLE IF NOT EXISTS vytron.analytics_report_schedules_by_tenant (
  tenant_id uuid,
  report_id uuid,
  name text,
  report_type text,
  frequency text,
  timezone text,
  local_time text,
  weekday int,
  month_day int,
  recipients_json text,
  enabled boolean,
  next_run_at timestamp,
  created_by uuid,
  updated_at timestamp,
  last_run_at timestamp,
  last_status text,
  max_attempts int,
  retry_delay_seconds int,
  report_config_json text,
  PRIMARY KEY ((tenant_id), report_id)
);
CREATE TABLE IF NOT EXISTS vytron.analytics_report_schedule_due_by_shard (
  shard int,
  next_run_at timestamp,
  report_id uuid,
  tenant_id uuid,
  scheduled_for timestamp,
  attempts int,
  trigger_type text,
  PRIMARY KEY ((shard), next_run_at, report_id)
) WITH CLUSTERING ORDER BY (next_run_at ASC, report_id ASC);


-- Scheduled analytics report runs and privacy-safe delivery audit history.
CREATE TABLE IF NOT EXISTS vytron.analytics_report_runs_by_tenant_month (
  tenant_id uuid, run_month date, started_at timestamp, run_id uuid,
  report_id uuid, report_name text, report_type text, trigger_type text,
  scheduled_for timestamp, period_start date, period_end date, status text,
  attempt_count int, recipient_count int, error_code text, completed_at timestamp,
  actor_id uuid, PRIMARY KEY ((tenant_id, run_month), started_at, run_id)
) WITH CLUSTERING ORDER BY (started_at DESC, run_id ASC);
CREATE TABLE IF NOT EXISTS vytron.analytics_report_delivery_audit_by_tenant_month (
  tenant_id uuid, event_month date, occurred_at timestamp, event_id uuid,
  run_id uuid, report_id uuid, event_type text, status text,
  attempt_count int, recipient_count int, error_code text,
  PRIMARY KEY ((tenant_id, event_month), occurred_at, event_id)
) WITH CLUSTERING ORDER BY (occurred_at DESC, event_id ASC);


-- Aggregate PDF report download history by tenant and UTC month.
CREATE TABLE IF NOT EXISTS vytron.analytics_report_downloads_by_tenant_month (
  tenant_id uuid, download_month date, downloaded_at timestamp, download_id uuid,
  report_type text, period_start date, period_end date, file_name text,
  file_size_bytes bigint, actor_id uuid, storage_key text, expires_at timestamp,
  PRIMARY KEY ((tenant_id, download_month), downloaded_at, download_id)
) WITH CLUSTERING ORDER BY (downloaded_at DESC, download_id ASC);

-- Retained report artifact lookup, expiry queue and workspace retention policy.
CREATE TABLE IF NOT EXISTS vytron.analytics_report_downloads_by_id (
  tenant_id uuid, download_id uuid, download_month date, downloaded_at timestamp,
  report_type text, period_start date, period_end date, file_name text,
  file_size_bytes bigint, actor_id uuid, storage_key text, expires_at timestamp,
  PRIMARY KEY ((tenant_id), download_id)
);
CREATE TABLE IF NOT EXISTS vytron.analytics_report_expired_files_by_shard (
  shard int, expires_at timestamp, tenant_id uuid, download_id uuid,
  download_month date, downloaded_at timestamp, storage_key text,
  PRIMARY KEY ((shard), expires_at, download_id)
) WITH CLUSTERING ORDER BY (expires_at ASC, download_id ASC);
CREATE TABLE IF NOT EXISTS vytron.analytics_report_retention_by_tenant (
  tenant_id uuid PRIMARY KEY, retention_days int, updated_by uuid, updated_at timestamp
);

-- Advanced analytics: custom chart definitions and expiring share links.
CREATE TABLE IF NOT EXISTS vytron.analytics_custom_charts_by_tenant (
  tenant_id uuid, chart_id uuid, name text, metric text, chart_type text,
  days int, created_by uuid, created_at timestamp, updated_at timestamp,
  PRIMARY KEY ((tenant_id), chart_id)
);
CREATE TABLE IF NOT EXISTS vytron.analytics_shared_reports_by_token (
  token_hash text PRIMARY KEY, tenant_id uuid, share_id uuid, download_id uuid,
  storage_key text, file_name text, created_at timestamp, expires_at timestamp,
  revoked boolean
);
CREATE TABLE IF NOT EXISTS vytron.analytics_shared_reports_by_tenant (
  tenant_id uuid, share_id uuid, download_id uuid, file_name text,
  created_at timestamp, expires_at timestamp, revoked boolean, created_by uuid,
  token_hash text, PRIMARY KEY ((tenant_id), share_id)
);
CREATE TABLE IF NOT EXISTS vytron.analytics_report_worker_heartbeat_by_environment (
  environment_id text PRIMARY KEY, last_seen_at timestamp, last_success_at timestamp,
  last_error_code text, processed_count int, expired_files_count int
);

-- Owner-managed analytics alert rules, tenant discovery, cooldown state and event history.
CREATE TABLE IF NOT EXISTS vytron.analytics_alert_rules_by_tenant (
  tenant_id uuid, rule_id uuid, name text, alert_type text, config_json text,
  enabled boolean, cooldown_seconds int, created_by uuid, created_at timestamp,
  updated_at timestamp, notification_user_ids_json text, escalation_after_seconds int,
  escalation_user_ids_json text, ack_sla_seconds int, resolution_sla_seconds int,
  PRIMARY KEY ((tenant_id), rule_id)
);
CREATE TABLE IF NOT EXISTS vytron.analytics_alert_rule_tenants_by_shard (
  shard int, tenant_id uuid, updated_at timestamp, PRIMARY KEY ((shard), tenant_id)
);
CREATE TABLE IF NOT EXISTS vytron.analytics_alert_dedup_by_tenant_rule (
  tenant_id uuid, rule_id uuid, fingerprint text, last_triggered_at timestamp,
  PRIMARY KEY ((tenant_id, rule_id), fingerprint)
);
CREATE TABLE IF NOT EXISTS vytron.analytics_alert_events_by_tenant_month (
  tenant_id uuid, event_month date, occurred_at timestamp, event_id uuid,
  rule_id uuid, rule_name text, alert_type text, severity text, title text, body text,
  fingerprint text, observed_value text, threshold_value text, delivery_channels text,
  status text, acknowledged_by uuid, acknowledged_at timestamp, resolved_by uuid,
  resolved_at timestamp, escalation_at timestamp, escalation_recipients_json text,
  escalated_at timestamp, escalation_channels text, ack_sla_seconds int,
  resolution_sla_seconds int,
  PRIMARY KEY ((tenant_id, event_month), occurred_at, event_id)
) WITH CLUSTERING ORDER BY (occurred_at DESC, event_id ASC);

CREATE TABLE IF NOT EXISTS vytron.analytics_alert_anomaly_evaluations_by_tenant_day (
  tenant_id uuid, evaluation_day date, evaluated_at timestamp,
  PRIMARY KEY ((tenant_id), evaluation_day)
);

CREATE TABLE IF NOT EXISTS vytron.analytics_alert_event_lookup_by_tenant (
  tenant_id uuid, event_id uuid, event_month date, occurred_at timestamp,
  PRIMARY KEY ((tenant_id), event_id)
);

CREATE TABLE IF NOT EXISTS vytron.analytics_alert_escalations_by_shard (
  shard int, escalation_at timestamp, event_id uuid, tenant_id uuid,
  event_month date, occurred_at timestamp,
  PRIMARY KEY ((shard), escalation_at, event_id)
) WITH CLUSTERING ORDER BY (escalation_at ASC, event_id ASC);

-- Immutable audit trails for alert state transitions, escalations and rule changes.
CREATE TABLE IF NOT EXISTS vytron.analytics_alert_audit_by_tenant_event (
  tenant_id uuid, event_id uuid, occurred_at timestamp, audit_id uuid,
  rule_id uuid, action text, actor_id uuid, status text, details_json text,
  PRIMARY KEY ((tenant_id, event_id), occurred_at, audit_id)
) WITH CLUSTERING ORDER BY (occurred_at ASC, audit_id ASC);

CREATE TABLE IF NOT EXISTS vytron.analytics_alert_audit_by_tenant_month (
  tenant_id uuid, event_month date, occurred_at timestamp, audit_id uuid,
  event_id uuid, rule_id uuid, action text, actor_id uuid, status text, details_json text,
  PRIMARY KEY ((tenant_id, event_month), occurred_at, audit_id)
) WITH CLUSTERING ORDER BY (occurred_at DESC, audit_id ASC);


-- Stalwart mail domain claims and tenant-scoped mailbox mappings.
CREATE TABLE IF NOT EXISTS vytron.mail_domain_claims_by_name (
  domain_name text PRIMARY KEY, tenant_id uuid, verification_token text,
  verification_status text, status text, stalwart_domain_id text,
  created_at timestamp, updated_at timestamp
);
CREATE TABLE IF NOT EXISTS vytron.mail_domains_by_tenant (
  tenant_id uuid, domain_name text, verification_status text, status text,
  verification_token text, stalwart_domain_id text, created_at timestamp,
  updated_at timestamp, PRIMARY KEY ((tenant_id), domain_name)
);
CREATE TABLE IF NOT EXISTS vytron.mailbox_claims_by_email (
  email text PRIMARY KEY, tenant_id uuid, mailbox_id uuid, status text,
  created_at timestamp, updated_at timestamp
);
CREATE TABLE IF NOT EXISTS vytron.mailboxes_by_tenant (
  tenant_id uuid, mailbox_id uuid, email text, domain_name text,
  stalwart_account_id text, display_name text, quota_bytes bigint,
  status text, created_at timestamp, updated_at timestamp,
  PRIMARY KEY ((tenant_id), mailbox_id)
);



-- Shared Team Inbox integration for hosted Stalwart mailboxes.
CREATE TABLE IF NOT EXISTS vytron.mailbox_sync_credentials_by_mailbox (
  tenant_id uuid, mailbox_id uuid, email text, stalwart_account_id text,
  api_key_id text, api_key_cipher text, enabled boolean, email_state text,
  last_sync_at timestamp, created_at timestamp, updated_at timestamp,
  PRIMARY KEY ((tenant_id, mailbox_id))
);
CREATE TABLE IF NOT EXISTS vytron.mailbox_sync_registry_by_shard (
  shard int, tenant_id uuid, mailbox_id uuid, email text,
  stalwart_account_id text, enabled boolean, created_at timestamp,
  PRIMARY KEY ((shard), tenant_id, mailbox_id)
);
CREATE TABLE IF NOT EXISTS vytron.mail_thread_conversations_by_mailbox (
  tenant_id uuid, mailbox_id uuid, thread_id text, conversation_id uuid,
  inbox_bucket text, subject text, external_contact_id text,
  created_at timestamp, updated_at timestamp,
  PRIMARY KEY ((tenant_id, mailbox_id), thread_id)
);
CREATE TABLE IF NOT EXISTS vytron.mail_messages_by_mailbox (
  tenant_id uuid, mailbox_id uuid, jmap_email_id text, thread_id text,
  conversation_id uuid, message_id timeuuid, direction text,
  received_at timestamp, synced_at timestamp,
  PRIMARY KEY ((tenant_id, mailbox_id), jmap_email_id)
);


-- Durable outbox for repairable Customer 360 deal/task secondary indexes.
CREATE TABLE IF NOT EXISTS vytron.customer360_index_outbox_by_shard (
  shard int, created_at timestamp, event_id uuid, tenant_id uuid, contact_id uuid,
  resource_type text, resource_id uuid, action text, updated_at timestamp, payload_json text,
  PRIMARY KEY ((shard), created_at, event_id)
) WITH CLUSTERING ORDER BY (created_at ASC, event_id ASC);
CREATE TABLE IF NOT EXISTS vytron.customer360_index_worker_heartbeat_by_environment (
  environment_id text PRIMARY KEY, last_seen_at timestamp, last_success_at timestamp,
  last_error_code text, processed_count bigint
);


-- Production workflow operations: dead-letter records, scheduler lease and time triggers.
CREATE TABLE IF NOT EXISTS vytron.workflow_dead_letters_by_tenant (
  tenant_id uuid, run_id timeuuid, workflow_id uuid, failed_at timestamp, trigger_source text,
  attempts int, error_text text, payload_json text, status text, retry_count int, resolved_at timestamp,
  PRIMARY KEY ((tenant_id), run_id)
);
CREATE TABLE IF NOT EXISTS vytron.workflow_scheduler_leases_by_name (
  lease_name text PRIMARY KEY, worker_id text, lease_token uuid, lease_until timestamp, updated_at timestamp
);
CREATE TABLE IF NOT EXISTS vytron.workflow_worker_heartbeat_by_environment (
  environment_id text PRIMARY KEY, worker_id text, last_seen_at timestamp, last_success_at timestamp, last_error_code text
);
CREATE TABLE IF NOT EXISTS vytron.workflow_schedule_due_by_shard (
  shard int, due_at timestamp, tenant_id uuid, workflow_id uuid, version int, interval_minutes int,
  PRIMARY KEY ((shard), due_at, workflow_id)
) WITH CLUSTERING ORDER BY (due_at ASC, workflow_id ASC);
CREATE TABLE IF NOT EXISTS vytron.tasks_due_by_shard (
  shard int, due_at timestamp, task_id uuid, tenant_id uuid, contact_id uuid, title text, status text,
  PRIMARY KEY ((shard), due_at, task_id)
) WITH CLUSTERING ORDER BY (due_at ASC, task_id ASC);
CREATE TABLE IF NOT EXISTS vytron.task_overdue_events_by_tenant (
  tenant_id uuid, task_id uuid, due_at timestamp, event_id uuid, emitted_at timestamp,
  PRIMARY KEY ((tenant_id), task_id, due_at)
);


-- Rotating sessions and immediate access-token revocation.
CREATE TABLE IF NOT EXISTS vytron.auth_refresh_sessions_by_token_hash (
  token_hash text PRIMARY KEY, tenant_id uuid, user_id uuid, created_at timestamp,
  expires_at timestamp, revoked_at timestamp
);
CREATE TABLE IF NOT EXISTS vytron.auth_revoked_access_tokens_by_jti (
  jti text PRIMARY KEY, revoked_at timestamp
);

-- Tenant-scoped invitations with single-use hashes; raw tokens are never stored.
CREATE TABLE IF NOT EXISTS vytron.team_invitations_by_token_hash (
  token_hash text PRIMARY KEY, tenant_id uuid, email text, role text, status text,
  created_by uuid, created_at timestamp, expires_at timestamp, accepted_by uuid, accepted_at timestamp
);
CREATE TABLE IF NOT EXISTS vytron.team_invitations_by_tenant (
  tenant_id uuid, created_at timestamp, token_hash text, email text, role text,
  status text, expires_at timestamp, created_by uuid,
  PRIMARY KEY ((tenant_id), created_at, token_hash)
) WITH CLUSTERING ORDER BY (created_at DESC, token_hash ASC);

CREATE TABLE IF NOT EXISTS vytron.auth_refresh_sessions_by_user (
  tenant_id uuid, user_id uuid, created_at timestamp, token_hash text,
  expires_at timestamp, revoked_at timestamp,
  PRIMARY KEY ((tenant_id,user_id), created_at, token_hash)
) WITH CLUSTERING ORDER BY (created_at DESC, token_hash ASC);

-- Tenant registry and bounded Customer 360 canonical reconciliation state.
CREATE TABLE IF NOT EXISTS vytron.tenant_registry_by_shard (
  shard int, tenant_id uuid, created_at timestamp,
  PRIMARY KEY ((shard), tenant_id)
);
CREATE TABLE IF NOT EXISTS vytron.customer360_reconciliation_state_by_tenant (
  tenant_id uuid, resource_type text, paging_state blob,
  last_page_at timestamp, last_completed_at timestamp,
  PRIMARY KEY ((tenant_id), resource_type)
);
CREATE TABLE IF NOT EXISTS vytron.customer360_reconciliation_worker_heartbeat_by_environment (
  environment_id text PRIMARY KEY, last_seen_at timestamp, last_success_at timestamp,
  last_error_count int, tenants_seen int, pages_processed int, projections_repaired int
);

CREATE TABLE IF NOT EXISTS vytron.customer360_reconciliation_shard_state_by_shard (
  shard int PRIMARY KEY, paging_state blob, updated_at timestamp
);

CREATE TABLE IF NOT EXISTS vytron.campaign_schedule_due_by_shard (
  shard int, scheduled_at timestamp, campaign_id uuid, tenant_id uuid,
  PRIMARY KEY ((shard), scheduled_at, campaign_id)
) WITH CLUSTERING ORDER BY (scheduled_at ASC, campaign_id ASC);

CREATE TABLE IF NOT EXISTS vytron.campaign_scheduler_worker_heartbeat_by_environment (
  environment_id text PRIMARY KEY, worker_id text, last_seen_at timestamp,
  last_success_at timestamp, last_error_code text,
  launched_count int, deferred_count int, removed_count int
);


-- Tenant-selected local Ollama model preferences. Model selection is validated
-- against models installed on the local Ollama instance before it is saved.
CREATE TABLE IF NOT EXISTS vytron.ai_preferences_by_tenant (
  tenant_id uuid PRIMARY KEY,
  model text,
  updated_at timestamp,
  updated_by uuid
);


-- Privacy-conscious local AI suggestion audit: metadata only, never prompt or reply text.
CREATE TABLE IF NOT EXISTS vytron.ai_reply_suggestion_audit_by_tenant_day (
  tenant_id uuid,
  event_day date,
  created_at timestamp,
  event_id uuid,
  conversation_id uuid,
  actor_id uuid,
  model text,
  redacted boolean,
  status text,
  rating text,
  feedback_at timestamp,
  PRIMARY KEY ((tenant_id,event_day), created_at, event_id)
) WITH CLUSTERING ORDER BY (created_at DESC, event_id ASC);



-- Replaceable dirty marker per tenant/day; a dirty token prevents lost concurrent updates.
CREATE TABLE IF NOT EXISTS vytron.analytics_rollup_dirty_by_shard (
  shard int,
  tenant_id uuid,
  metric_day date,
  dirty_token uuid,
  touched_at timestamp,
  PRIMARY KEY ((shard), tenant_id, metric_day)
);

-- Full daily aggregate materialization; event ledger remains authoritative.
CREATE TABLE IF NOT EXISTS vytron.analytics_daily_rollups_by_tenant_day (
  tenant_id uuid,
  metric_day date,
  rolled_at timestamp,
  event_count bigint,
  metrics_json text,
  PRIMARY KEY ((tenant_id), metric_day)
) WITH CLUSTERING ORDER BY (metric_day DESC);

CREATE TABLE IF NOT EXISTS vytron.analytics_rollup_worker_heartbeat_by_environment (
  environment_id text PRIMARY KEY,
  worker_id text,
  last_seen_at timestamp,
  last_success_at timestamp,
  last_error_count int,
  last_rollups int,
  last_error_code text
);


-- Tenant-owned internal knowledge used only when explicitly enabled by the agent.
CREATE TABLE IF NOT EXISTS vytron.ai_knowledge_documents_by_tenant (
  tenant_id uuid,
  document_id uuid,
  title text,
  body text,
  tags_json text,
  status text,
  created_by uuid,
  created_at timestamp,
  updated_by uuid,
  updated_at timestamp,
  PRIMARY KEY ((tenant_id), document_id)
);


-- Transient Customer 360 summary audit: metadata only, never the generated summary text.
CREATE TABLE IF NOT EXISTS vytron.ai_contact_summary_audit_by_tenant_day (
  tenant_id uuid,
  event_day date,
  created_at timestamp,
  event_id uuid,
  contact_id uuid,
  actor_id uuid,
  model text,
  redacted boolean,
  status text,
  PRIMARY KEY ((tenant_id,event_day), created_at, event_id)
) WITH CLUSTERING ORDER BY (created_at DESC, event_id ASC);


-- Tenant-scoped campaign approval state and immutable decision history.
CREATE TABLE IF NOT EXISTS vytron.campaign_approval_by_campaign (
  tenant_id uuid,
  campaign_id uuid,
  approval_status text,
  requested_by uuid,
  requested_at timestamp,
  approved_by uuid,
  approved_at timestamp,
  decision_note text,
  PRIMARY KEY ((tenant_id), campaign_id)
);

CREATE TABLE IF NOT EXISTS vytron.campaign_approval_events_by_tenant (
  tenant_id uuid,
  campaign_id uuid,
  created_at timestamp,
  event_id uuid,
  actor_id uuid,
  action text,
  note text,
  PRIMARY KEY ((tenant_id,campaign_id), created_at, event_id)
) WITH CLUSTERING ORDER BY (created_at DESC, event_id ASC);


-- One tenant-owned, timezone-aware send window for Campaign Studio.
CREATE TABLE IF NOT EXISTS vytron.campaign_send_windows_by_tenant (
  tenant_id uuid PRIMARY KEY,
  enabled boolean,
  timezone text,
  start_time text,
  end_time text,
  weekdays_json text,
  updated_at timestamp,
  updated_by uuid
);
