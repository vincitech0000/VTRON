# Advanced analytics reporting

## CSV exports

Authenticated workspace users can download daily workspace activity as CSV:

`GET /v1/analytics/export/overview.csv?start_date=YYYY-MM-DD&end_date=YYYY-MM-DD`

- Dates are inclusive and interpreted in UTC.
- Maximum range is 366 days.
- Rows are tenant-scoped and include the existing workspace metric keys.
- CSV exports contain aggregate counts only; no contact details or message content.
- Invalid dates, reversed ranges and oversized ranges return HTTP 422.

The Analytics page provides date inputs and a CSV download action. The download uses the signed-in user's bearer token and does not expose an unauthenticated export URL.

## Owner-managed dashboard layout

Authenticated users can read the current layout:

`GET /v1/analytics/dashboard-preferences`

Workspace owners can save the visible sections:

`PUT /v1/analytics/dashboard-preferences`

Request body:

```json
{
  "widgets": ["workspace_activity", "campaign_delivery", "customer_lifecycle"]
}
```

Supported widgets are `workspace_activity`, `campaign_delivery`, and `customer_lifecycle`. The list must contain at least one unique supported widget. Non-owner writes return HTTP 403. Preferences are stored per tenant in Cassandra and applied by the Analytics page.

## Cassandra setup

For existing installations, apply:

`database/advanced_analytics_reporting.cql`

Fresh installations receive the same table through `database/schema.cql`.

No database migration or production deployment is performed by this repository change.

## Current scope and follow-up

This milestone provides bounded custom-date CSV exports and saved dashboard section layouts. PDF rendering, scheduled report delivery, and a durable scheduler/worker are not included yet; they require a report-rendering and delivery lifecycle with configured mail transport, retry/lease handling, and owner controls. The current export endpoint is intentionally aggregate-only.
