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
