# Advanced analytics reporting

## CSV exports and dashboard layout

Authenticated workspace users can download daily workspace activity as CSV:

`GET /v1/analytics/export/overview.csv?start_date=YYYY-MM-DD&end_date=YYYY-MM-DD`

Dates are inclusive UTC dates; CSV exports are limited to 366 days and contain aggregate metrics only. Dashboard layout is saved per tenant using `GET/PUT /v1/analytics/dashboard-preferences`. Supported sections are workspace activity, campaign delivery and customer lifecycle.

## Custom chart builder

Workspace owners can create and manage saved charts. All metrics are selected from the fixed `METRICS` whitelist; the API never accepts arbitrary SQL, Cassandra identifiers or user-supplied expressions.

- `GET /v1/analytics/custom-charts`
- `POST /v1/analytics/custom-charts`
- `PUT /v1/analytics/custom-charts/{chart_id}`
- `DELETE /v1/analytics/custom-charts/{chart_id}`
- `GET /v1/analytics/custom-charts/{chart_id}/data`

Create/update body:

```json
{
  "name": "New contacts",
  "metric": "contacts_created",
  "chart_type": "line",
  "days": 30
}
```

Names are limited to 60 characters. Chart types are `bar`, `line` and `pie`; date ranges are 7, 14, 30 or 90 days. Saved chart definitions are tenant-partitioned in Cassandra. Data reads query the existing tenant/day/metric analytics partitions only.

## Share archived reports

Workspace owners can create a public bearer link to an existing archived CSV or PDF:

`POST /v1/analytics/shared-reports`

```json
{
  "download_id": "00000000-0000-0000-0000-000000000000",
  "expires_in_days": 7
}
```

The response includes a one-time share path. The raw random token is never stored; Cassandra stores only its SHA-256 hash. Anyone who has the link can download the file without signing in, so links should be treated like passwords. Lifetime is 1–30 days and is capped at the original report's archive expiry. If the artifact expires or is purged first, the share no longer returns a file.

Owners can list and revoke links:

- `GET /v1/analytics/shared-reports?limit=100`
- `DELETE /v1/analytics/shared-reports/{share_id}`

Revocation blocks the public endpoint immediately after the Cassandra update. Shared links do not extend the report's underlying archive retention.

## Scheduled delivery monitoring

Owners can inspect schedule state, due-queue backlog, oldest queue lag, worker heartbeat, recent failures and whether SMTP has a configured host:

`GET /v1/analytics/report-delivery-monitor`

The response intentionally excludes SMTP secrets, recipient addresses and raw provider error text. The queue monitor checks all 32 due-index shards with a limit of 100 due rows per shard; when a shard reaches that limit, `queue.scan_truncated` marks the backlog as a lower-bound sample. The worker heartbeat is written after each successful poll and carries only normalized error code `worker_poll_error` when a poll fails.

Set `VYTRON_ENVIRONMENT_ID` consistently on the API and the single report worker for the environment. It defaults to `default`. Set `VYTRON_REPORT_POLL_SECONDS` to the worker poll interval; monitoring considers a heartbeat healthy for up to three poll intervals (minimum 90 seconds). Run one report worker replica per environment, consistent with the existing due-queue processing model.

## Cassandra setup

For existing installations, apply these migrations in order:

1. `database/scheduled_analytics_reports.cql`
2. `database/analytics_report_history.cql`
3. `database/analytics_dashboard_delivery_controls.cql`
4. `database/advanced_analytics_dashboards.cql`
5. `database/analytics_alerts.cql`
6. `database/analytics_alert_lifecycle.cql`
7. `database/analytics_alert_reporting.cql`
8. `database/analytics_alert_management_reports.cql`

Fresh installations receive the complete table definitions through `database/schema.cql`. This repository change does not run production migrations or deploy services. The worker must be updated and restarted before its heartbeat will appear; existing saved reports and downloads are not backfilled into shared links.

## Analytics alerts and automated notifications

Workspace owners can create, edit, pause, resume and delete alert rules in the Analytics page:

- `GET /v1/analytics/alert-rules`
- `POST /v1/analytics/alert-rules`
- `PUT /v1/analytics/alert-rules/{rule_id}`
- `DELETE /v1/analytics/alert-rules/{rule_id}`
- `GET /v1/analytics/alerts?months=1&limit=100`

Alert types:

- **Scheduled report delivery failure:** notify when a report delivery attempt fails. Events include only a normalized failure category and short report references.
- **Queue delay:** notify when a due report is overdue beyond the configured threshold (60–86,400 seconds).
- **Unusual metric change:** compare yesterday's completed UTC-day metric count to the average of the preceding 3–30 completed days. Rules support a change threshold (10–1,000%), increase/decrease/any direction, and a minimum baseline count to avoid low-volume noise. Supported metrics are the existing workspace analytics metric allowlist; arbitrary queries are not accepted.

Rules allow a 60–86,400 second cooldown. Repeated queue-delay events use this cooldown; retry failures for the same scheduled report share a cooldown key, preventing one email per retry. The same report-attempt failure is recorded once per worker attempt. A metric anomaly is evaluated once per tenant per UTC day and will not repeatedly alert on the same metric/day. Baseline evaluation is checkpointed in Cassandra.

Alerts are sent as in-app notifications to active workspace owners and appear in the existing Notifications page. When `SMTP_HOST` is configured, alert emails are also sent BCC to active owners by default. Set `VYTRON_ANALYTICS_ALERT_EMAIL=false` to disable alert email while keeping in-app notifications. SMTP settings are shared with existing scheduled report delivery and OTP email.

The report worker reads a sharded tenant discovery index, evaluates metric anomalies once daily, and checks due report rows for queue delay. One worker replica per environment is required; cooldown and evaluation checkpointing are not a distributed multi-worker claim protocol. The existing report worker heartbeat and delivery monitor remain available.

For existing installations, apply `database/analytics_alerts.cql` after `database/advanced_analytics_dashboards.cql`, then update/restart the API and the report worker. Alert rules and history start accumulating after the migration; historical anomalies and prior report failures are not backfilled.

## Alert acknowledgement, resolution and escalation

Workspace owners can review active workspace members at `GET /v1/analytics/alert-recipients` and select who receives each rule's notifications. Rule create/update accepts:

```json
{
  "notification_user_ids": ["<active-workspace-user-uuid>"],
  "escalation_after_seconds": 900,
  "escalation_user_ids": ["<active-workspace-user-uuid>"]
}
```

An empty `notification_user_ids` list preserves the default of notifying active workspace owners. An empty `escalation_user_ids` list escalates to active owners. Member IDs are validated against the current tenant and active membership on every rule save; inactive or cross-tenant IDs are rejected. Escalation is optional and supports one stage after 60 seconds to 7 days. Only alerts still open at the due time are escalated, and each event is escalated at most once.

Alert history includes `status` (`open`, `acknowledged` or `resolved`) and actor/timestamp metadata. Owners can acknowledge or resolve an alert:

- `POST /v1/analytics/alerts/{event_id}/acknowledge`
- `POST /v1/analytics/alerts/{event_id}/resolve`

Acknowledgement and resolution cancel a pending escalation. Resolution can be performed directly from open or acknowledged; a resolved alert cannot be acknowledged again. Repeating the same state transition is idempotent. Event IDs are tenant-scoped and resolved through a dedicated lookup table.

The report worker drains the durable, sharded escalation due index on each poll. One worker replica per environment remains required, consistent with the existing report queue and alert cooldown design. A queued escalation is removed after successful notification or when the event is no longer open; transient persistence/notification failures leave it for a later poll. This is a single escalation stage, not a multi-level on-call rotation.

For existing installations, apply `database/analytics_alert_lifecycle.cql` after `database/analytics_alerts.cql`, then update/restart the API and the single analytics report worker. Fresh installs receive these columns and tables through `database/schema.cql`. No production migration or deployment is performed by this repository change.

## Alert analytics, SLA performance and audit reporting

Alert rules now set acknowledgement and resolution SLA targets in seconds (`ack_sla_seconds` and `resolution_sla_seconds`); both accept 60 seconds through 7 days. Defaults are 900 seconds to acknowledge and 3,600 seconds to resolve. Each new alert stores a snapshot of its rule's targets, so later rule edits do not rewrite historical SLA commitments.

Owner-only analytics endpoint:

- `GET /v1/analytics/alert-analytics?days=30` (7–90 days)

The response includes alert totals and status/type breakdowns, daily activity, acknowledgement and resolution SLA compliance, breached and still-pending targets, average/p50/p90 completion times, and escalation volume. Escalation metrics include scheduled, sent, cancelled, still pending, overdue and dispatch delay percentiles. The monthly read is bounded to 200 events per month partition (at most four partitions for a 90-day window); `scan_truncated` is true when a monthly sample reaches its cap. Compliance percentages exclude alerts that remain inside their SLA window; open alerts beyond their target count as breaches. Historical events created before this migration have no SLA snapshots and are reported as not configured.

Append-only audit endpoints:

- `GET /v1/analytics/alert-audit?months=1&limit=100` for workspace alert/rule activity.
- `GET /v1/analytics/alerts/{event_id}/audit` for an event timeline.

The audit captures alert creation, acknowledgement, resolution, escalation dispatch and rule creation/update/deletion. Each entry records action, actor when known, timestamp, resulting status and minimal structured details. It deliberately excludes recipient email addresses, SMTP configuration and provider error text. Event-level audit history is partitioned by tenant and event; workspace reporting is partitioned by tenant and month. Only events created after this migration receive a creation entry; prior audit history is not backfilled.

For existing installations, apply `database/analytics_alert_reporting.cql` after `database/analytics_alert_lifecycle.cql`, then update/restart the API. The analytics report worker does not need a schema-specific code change for these metrics; its existing escalation loop writes the new audit entries. Fresh installations receive the complete schema from `database/schema.cql`. This repository change does not apply migrations or deploy services.

## Owner recovery for failed scheduled deliveries

Workspace owners can retry a failed report attempt from **Report execution history** using **Retry this period**. The retry endpoint is:

- `POST /v1/analytics/report-runs/{run_id}/retry?run_month=YYYY-MM-01`

The month parameter identifies the Cassandra history partition containing the run. Only a failed run in the authenticated tenant can be retried. VYTRON queues the original `scheduled_for` timestamp so the report period is reconstructed from the same scheduled occurrence, even if the schedule is currently paused. The retry is recorded as a new execution attempt with trigger type `retry`, and a privacy-safe `retry_queued` audit event is appended. A successful manual retry does not move the regular schedule's next-run time. Failed retry attempts continue through the schedule's configured bounded exponential retry policy.

The retry endpoint does not expose recipient addresses or provider error text. Owners should avoid repeatedly queueing the same failed run while a retry is already pending; queue processing is at-least-once and may deliver duplicates after a worker crash.

## Executive XLSX exports and live delivery monitoring

Owners can download a multi-sheet executive workbook:

- `GET /v1/analytics/export/alert-management.xlsx?start_date=YYYY-MM-DD&end_date=YYYY-MM-DD`

The workbook contains an executive summary, acknowledgement/resolution SLA compliance and percentile metrics, event-level alert outcomes, and escalation status/dispatch timing. It uses the same inclusive UTC 90-day limit and monthly 200-row partition caps as the alert CSV exports. The executive summary marks the data as a lower-bound sample if a monthly partition reaches its cap. The XLSX artifact is recorded in the existing tenant-scoped report download history and follows workspace retention. It excludes message bodies, recipient addresses and SMTP secrets.

The Analytics page refreshes the report delivery monitor and report history automatically every 60 seconds while open. The executive SLA view displays compliance progress, met/breached/pending counts, and average/P50/P90 response times. Manual refresh remains available. The report worker continues to be a single replica per environment.

## Alert exports, scheduled SLA summaries and management reports

Owners can export event-level alert/SLA data and append-only alert audit activity as CSV:

- `GET /v1/analytics/export/alerts.csv?start_date=YYYY-MM-DD&end_date=YYYY-MM-DD`
- `GET /v1/analytics/export/alert-audit.csv?start_date=YYYY-MM-DD&end_date=YYYY-MM-DD`

Both exports are tenant-scoped and limited to 90 inclusive UTC days. The alert-event export accepts an optional comma-separated `fields` allowlist; supported columns cover event/rule references, alert type/severity/state, created/acknowledged/resolved timestamps, acknowledgement/resolution durations and SLA outcomes, escalation scheduling/delivery timing and delivery channels. The audit export includes event/rule/audit references, action, actor, state, timestamp and structured details. Neither export includes notification recipient addresses, SMTP credentials or alert message bodies. Generated CSV files are recorded in report download history and retained according to the workspace report-retention policy. Monthly export reads are bounded to 200 rows per month partition; a trailing note is included if a partition reaches the cap.

A new PDF report type, `alert_sla`, is available through `POST /v1/analytics/reports/generate` and through the existing scheduled report service. Alert SLA PDF ranges are limited to 90 days. The optional `report_config` object controls which sections are included:

```json
{
  "report_type": "alert_sla",
  "start_date": "2026-12-01",
  "end_date": "2026-12-31",
  "report_config": {
    "sections": [
      "summary",
      "acknowledgement_sla",
      "resolution_sla",
      "escalation_performance",
      "daily_trend",
      "recent_events",
      "audit_log"
    ]
  }
}
```

Supported sections are `summary`, `acknowledgement_sla`, `resolution_sla`, `escalation_performance`, `daily_trend`, `recent_events` and `audit_log`. At least one supported section must be selected; unknown or duplicate sections are rejected. If omitted, all sections are included. The PDF contains aggregate performance and limited recent audit/event references; it excludes message bodies and recipient addresses.

Scheduled report definitions now persist `report_config_json`. For an `alert_sla` schedule, `report_config: {"sections":[...]}` saves the selected sections. The existing daily, weekly and monthly scheduler, retry policy, tenant-validated recipients, archive and delivery history are reused. The single report worker reads the stored configuration at execution time so edits apply to the next scheduled run.

For existing installations, apply `database/analytics_alert_management_reports.cql` after `database/analytics_alert_reporting.cql`, then update/restart the API and report worker. Fresh installs receive the schedule configuration column through `database/schema.cql`. Existing schedules default to the complete alert SLA report when their configuration column is null. Historical alerts and audit entries are not backfilled or rewritten.


## Report execution history filters and export

Workspace owners can narrow execution history using exact filters:

- `GET /v1/analytics/report-runs?months=3&limit=50&status=failed`
- Optional `trigger_type=scheduled|manual|retry` and `report_id=<UUID>` filters can be combined.
- `GET /v1/analytics/export/report-runs.csv?months=3&status=failed&trigger_type=retry`

The history endpoint and CSV export use the same tenant-scoped Cassandra month partitions and bounded row limit. Filters are applied to the bounded result set; they do not cause unbounded scans or arbitrary Cassandra queries. CSV contains execution metadata and normalized error categories only, never recipient email addresses or raw SMTP/provider responses. The export is an owner-only stream and does not create a separate archive artifact.
