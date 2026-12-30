# PDF exports and scheduled analytics reports

## PDF downloads

Authenticated workspace members can download an aggregate PDF:

`GET /v1/analytics/export/{report_type}.pdf?start_date=YYYY-MM-DD&end_date=YYYY-MM-DD`

Supported report types:

- `overview`: daily workspace activity metrics.
- `campaign_delivery`: aggregate queued/sent/delivered/failed/suppressed outcomes.
- `customer_lifecycle`: distinct contacts observed at each lifecycle event stage.

Dates are inclusive UTC dates; the maximum range is 366 days. Campaign and lifecycle reports also enforce their existing 10,000- and 20,000-event scan budgets. PDF exports contain aggregate metrics only, not contact details or message content.

## Owner-managed schedules

Workspace owners can manage schedules:

- `GET /v1/analytics/report-schedules`
- `POST /v1/analytics/report-schedules`
- `POST /v1/analytics/report-schedules/{report_id}/enabled` with `{"enabled": true|false}`

Create body example:

```json
{
  "name": "Weekly activity",
  "report_type": "overview",
  "frequency": "weekly",
  "timezone": "Asia/Kolkata",
  "local_time": "09:00",
  "weekday": 0,
  "month_day": 1,
  "recipient_emails": ["owner@example.com"]
}
```

- Report type is `overview`, `campaign_delivery`, or `customer_lifecycle`.
- Frequency is daily, weekly, or monthly.
- Times use an IANA timezone. Weekly weekday uses Monday=0 through Sunday=6. Monthly day is 1–28 to avoid missing dates in short months.
- Recipients must be active members of the same tenant. The API resolves email addresses through the existing email-to-user index and persists only tenant user IDs. Recipients are BCC'd so their addresses are not disclosed to one another.
- Daily reports cover the previous local calendar day; weekly reports cover the previous seven local calendar days; monthly reports cover the previous local calendar month.
- Owners can pause or re-enable a schedule.

## Worker and SMTP configuration

Docker Compose includes a separate `analytics-report-worker` service. It polls the Cassandra due index and sends PDF attachments using the same SMTP environment configuration as email OTP:

- `SMTP_HOST` (required)
- `SMTP_PORT` (default 587)
- `SMTP_FROM` (default `no-reply@localhost`)
- `SMTP_STARTTLS` (default true)
- `SMTP_USERNAME` and `SMTP_PASSWORD` (optional, provider-dependent)
- `VYTRON_REPORT_POLL_SECONDS` (default 30)

Run one worker replica per environment. Delivery retries use exponential backoff, capped at one hour. Delivery is at-least-once: if the worker crashes after the SMTP server accepts a message but before the Cassandra due row is removed, the report may be sent again. SMTP providers generally do not offer an end-to-end idempotency key, so duplicate delivery cannot be fully prevented by this worker.

## Cassandra setup

For existing installations, apply `database/scheduled_analytics_reports.cql`. Fresh installations receive the same tables through `database/schema.cql`.

No migration or deployment is run by this repository change. Configure SMTP and apply the migration before enabling schedules.

## Run history and delivery audit

Owners can inspect durable execution attempts and the append-only delivery event trail:

- `GET /v1/analytics/report-runs?months=3&limit=50`
- `GET /v1/analytics/report-delivery-audit?months=3&limit=100`

Both endpoints are owner-only and tenant-scoped. `months` is limited to 1–12 and `limit` to 1–200. Cassandra partitions are keyed by tenant and UTC month, so reads remain bounded. The UI displays report period, start/completion status, attempt number, recipient count and a normalized error category.

The worker writes a run row when an attempt starts, then updates it on success or failure. The audit trail records `run_started`, `delivery_succeeded`, and `delivery_failed` events. Error values are safe categories such as `smtp_configuration`, `recipient_resolution`, `report_generation`, `smtp_delivery`, and `smtp_connection`; raw SMTP/provider responses and recipient email addresses are not stored. Recipient count is metadata only.

For existing installations, apply `database/analytics_report_history.cql` after `database/scheduled_analytics_reports.cql`. Fresh installations receive both tables in `database/schema.cql`. Existing history is not backfilled: records begin when the new worker version and migration are deployed. The audit tables do not store PDF attachments; a failed or completed run records metadata only.

## On-demand PDF generation and download history

Authenticated workspace members can generate an aggregate PDF immediately:

`POST /v1/analytics/reports/generate`

Example JSON body:

```json
{
  "report_type": "campaign_delivery",
  "start_date": "2026-12-01",
  "end_date": "2026-12-30"
}
```

The response is a PDF attachment. The existing overview CSV export is also recorded in the same history ledger. The existing `GET /v1/analytics/export/{report_type}.pdf` endpoint remains supported and is also recorded. Both paths validate the report type, inclusive UTC date range and 366-day maximum. Successful generation creates a manual report-run record, a download ledger entry and a privacy-safe audit event. The ledger records when the server generated and began returning the PDF; it cannot prove that a browser successfully saved the file.

Owners can review CSV and PDF download history:

- `GET /v1/analytics/report-downloads?months=3&limit=100`

The history includes report type, file format, date range, filename, file size, timestamp and requesting user ID. CSV and PDF contents themselves are not retained in Cassandra.

## Editing and deleting schedules

Owners can update a schedule using:

`PUT /v1/analytics/report-schedules/{report_id}`

The request body uses the same fields as schedule creation. Supply either `recipient_emails` (verified workspace members) or `recipients` (tenant user IDs). An enabled schedule is recalculated and reinserted in the due index; a paused schedule stays paused. Owners can delete a schedule using:

`DELETE /v1/analytics/report-schedules/{report_id}`

Deleting a schedule does not remove historical run, audit or download records. A due retry row for a deleted schedule is treated as stale and discarded when the worker next encounters it.

For existing installations, apply `database/analytics_report_history.cql` after `database/scheduled_analytics_reports.cql`; the history migration includes the PDF download ledger. Fresh installations receive the table from `database/schema.cql`. No migration or deployment is performed automatically.

## Dashboard customization

Workspace owners can save an ordered list of visible dashboard sections and the default date range:

- `GET /v1/analytics/dashboard-preferences`
- `PUT /v1/analytics/dashboard-preferences`

The `widgets` array controls both visibility and display order. Supported values are `workspace_activity`, `campaign_delivery`, and `customer_lifecycle`. `default_days` must be 7, 14, or 30. The Analytics page provides visibility checkboxes and move-up/move-down controls.

## Scheduled delivery controls

Owners can queue a schedule for immediate delivery without changing its normal next-run time:

`POST /v1/analytics/report-schedules/{report_id}/run-now`

The API returns `202` once the immediate run has been queued. This works for paused schedules too; it does not enable or reschedule them. Manual attempts are marked as `manual` in report history.

Each schedule supports:

- `max_attempts`: 1–10 total attempts (default 5).
- `retry_delay_seconds`: 30–3600 seconds (default 30).

Retries use exponential backoff from the configured base delay and are capped at one hour. Once the attempt limit is reached, the due row is removed and the schedule status becomes `failed`; owners can use Run now after correcting the delivery issue. Retry values can be changed when editing a schedule.

## Retained report files

Generated CSV and PDF files are now archived so workspace members can download them again during their retention window. The existing download history includes the expiry timestamp and the Analytics page offers a Download again action.

Authenticated workspace members can fetch a retained file with:

`GET /v1/analytics/report-downloads/{download_id}/file`

The endpoint checks the caller's tenant, checks expiry and serves only the server-generated storage key. Expired or missing artifacts return `410`; unknown IDs return `404`.

Owners configure retention with:

- `GET /v1/analytics/report-retention`
- `PUT /v1/analytics/report-retention` using `{"retention_days": 30}`

Retention is 1–365 days, defaulting to 30 days. A changed value applies to newly generated files; already archived files keep their original expiry date. The analytics report worker deletes expired files and their download metadata and records a `download_expired` audit event.

### Storage deployment

Docker Compose mounts the named `report_data` volume at `/data/reports` in both the API and analytics report worker containers, using `VYTRON_REPORT_STORAGE_DIR`. Back up this volume along with Cassandra metadata. File contents are stored outside Cassandra; Cassandra stores the tenant-scoped metadata, lookup index and expiry queue.

The named Docker volume is shared only by containers on that Docker host. Before running multiple API/worker replicas across multiple hosts or Kubernetes nodes, replace this local archive with a shared persistent volume or S3-compatible object-storage adapter. Do not scale the worker to multiple replicas until the due/expiry queue claiming model is upgraded for distributed concurrency.

## Migration for these controls

For existing installations, apply `database/analytics_dashboard_delivery_controls.cql` after `database/scheduled_analytics_reports.cql` and `database/analytics_report_history.cql`. It adds the saved date-range column, retry policy columns, manual trigger discriminator, artifact lookup and expiry tables, and retention settings. New installations receive the complete definitions through `database/schema.cql`.

The migration does not backfill old download records with archived files. Retained files begin accumulating after this release and the migration are applied. Production migration, volume backup configuration and deployment are operator-managed; this repository change does not perform them.
