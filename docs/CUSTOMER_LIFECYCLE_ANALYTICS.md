# Customer Lifecycle Analytics

Customer Lifecycle Analytics is exposed through:

`GET /v1/analytics/customer-lifecycle?months=12`

The API accepts a month range from 1 to 12 and returns a distinct-contact
conversion funnel, monthly cohort activity/retention, and user-defined segment
performance. Every query is scoped by the authenticated tenant. Cassandra
reads are restricted to month/event-type partitions, with a hard cap of
20,000 lifecycle rows per request and a segment-definition lookup capped at
200 rows.

## Cassandra setup

Fresh installations include
`customer_lifecycle_events_by_tenant_month` in `database/schema.cql`.
Existing installations must apply
`database/customer_lifecycle_analytics.cql` before using the report.

The partition key is `(tenant_id, event_month, event_type)`. Event rows store
contact, resource and segment IDs, the contact's cohort month, and event time.
They do not store names, email addresses, phone numbers, message bodies or
raw provider errors.

## Event instrumentation

The application records these lifecycle events:

- `contact_created`: a contact is created.
- `conversation_started`: a conversation is created and linked to a contact.
- `deal_created`: a deal is created and linked to a contact.
- `deal_won`: a linked deal first moves into a recognized won state
  (`won`, `closed_won`, `closed won` or `successful`).
- `message_received`: an inbound message is added to a conversation linked
  to a contact.

Cohort month comes from the canonical contact `created_at` value. Retention
counts a cohort member as active in a month when a conversation, deal, or
inbound message lifecycle event is recorded for that contact. A contact is
counted once per cohort/month even when it has multiple qualifying events.

Segment membership is evaluated against the saved tenant segment definitions
at the time each lifecycle event is recorded. The event stores only matching
segment IDs. This is an event-time snapshot: later edits to a segment do not
rewrite older attribution. The API reports up to 50 segments with recorded
lifecycle events. Segment contact counts represent unique contacts observed
in at least one recorded funnel stage during the selected range; they are not
a live count of every contact that currently matches the segment definition.

## Interpretation and limits

Funnel values are distinct contacts reaching each stage during the selected
range, not a strict ordered conversion path. A deal may be created or won
without a linked conversation, so a later stage can exceed an earlier stage.
The per-stage conversion percentages are descriptive ratios, not causal
attribution.

Events begin accumulating after the migration and application instrumentation
are deployed. Older conversation and deal lifecycle events are not backfilled.
Contacts created before rollout may therefore have cohort activity without a
corresponding recorded contact-created funnel event. Segment attribution also
begins at rollout. The report is not a reconstruction of historical segment
membership.

Lifecycle telemetry is best-effort. A telemetry failure is logged and does not
block contact, conversation, deal or message operations. Apply the migration
before rollout to avoid missing early lifecycle events.
