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
