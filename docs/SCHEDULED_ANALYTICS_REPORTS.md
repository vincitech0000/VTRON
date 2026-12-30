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
