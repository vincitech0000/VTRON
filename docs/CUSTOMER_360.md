# Customer 360

Customer 360 is a tenant-scoped contact profile that combines the canonical contact row with linked deals, tasks, inbox conversations, and an append-only activity timeline.

## API

`GET /v1/contacts/{contact_id}/360?limit=50`

- Requires the existing VYTRON bearer token.
- The contact lookup is scoped by the authenticated tenant.
- `limit` is bounded to 1–200 and applies to each related collection.
- Activity uses Cassandra paging state: pass the returned `activity_next_cursor` as `activity_cursor` to load the next page. Cursors are opaque and should not be modified.
- Returns `contact`, `deals`, `tasks`, `conversations`, and `activity`.
- Invalid IDs return 400; a contact outside the current tenant returns 404.

## Cassandra query tables

The implementation uses partition-key lookups; it does not use `ALLOW FILTERING` or scan the tenant-wide resource tables for each profile.

- `deals_by_contact`: deal cards keyed by tenant and contact.
- `tasks_by_contact`: linked task cards keyed by tenant and contact.
- `conversations_by_contact`: linked inbox conversations.
- `customer_activity_by_contact`: newest-first activity timeline.

The existing `contacts_by_tenant`, `deals_by_tenant`, `tasks_by_tenant`, and inbox tables remain the canonical records.

## Applying the schema

For a fresh environment, the new tables are included in `database/schema.cql`.

For an existing Cassandra environment, apply the focused migration once:

```bash
cqlsh <CASSANDRA_HOST> <CASSANDRA_PORT> -u <CASSANDRA_USERNAME> -p '<CASSANDRA_PASSWORD>' -f database/customer360.cql
```

If Cassandra authentication is not enabled, omit `-u` and `-p`. Run this from a host that can reach the Cassandra node. Do not expose Cassandra publicly.

## Index maintenance

- Creating a contact writes its first timeline event.
- Creating/updating/deleting a deal or linked task maintains its contact index. Tasks accept an optional `contact_id`.
- Creating a linked conversation, changing its status/priority/assignee, and adding messages/notes updates the conversation index and activity timeline.
- Existing data can be indexed with the tenant-scoped backfill script. It is idempotent for the three materialized card tables and does not fabricate historical activity events. Existing tasks without `contact_id` remain unlinked until an operator associates them.

Cassandra does not provide relational transactions across arbitrary tables. Deal/task create, update and delete operations now use a logged Cassandra batch to append the canonical row change and its Customer 360 outbox event(s) together. The bulk association API uses the same pattern for each canonical contact-link update plus old/new contact index events. Materialized projection rows are updated inline after the batch and remain replayable from the outbox after an interrupted request; the index consumer and tenant-scoped reconciliation worker provide additional recovery. This does not make unrelated analytics, workflow and audit side effects part of the same cross-table transaction.

## Current scope

This release provides a read-oriented profile view and a contacts directory/profile UI at `/app/contacts` and `/app/contacts/{contact_id}`. It does not dispatch WhatsApp/Telegram messages, merge duplicate contacts, or create deals/tasks from this screen. Provider delivery remains governed by the existing inbox adapter status.

## Existing-data backfill

Run from a host with network access to Cassandra after applying the migration. The script requires an explicit tenant UUID to prevent accidental cluster-wide scans.

First preview the number of eligible records:

```bash
export CASSANDRA_HOSTS=127.0.0.1
export CASSANDRA_PORT=9042
export CASSANDRA_KEYSPACE=vytron
python backend/scripts/backfill_customer360.py --tenant-id <TENANT_UUID> --dry-run
```

Then apply the idempotent upserts:

```bash
python backend/scripts/backfill_customer360.py --tenant-id <TENANT_UUID>
```

For authenticated Cassandra, also set `CASSANDRA_USERNAME` and `CASSANDRA_PASSWORD`. Repeat once per tenant. The script indexes linked deals, linked tasks and linked conversations; it skips records without a contact association. It does not delete canonical data or invent historical activity.


## Channel consent

Consent is stored in `contact_channel_consent_by_contact`, partitioned by tenant and contact with a separate row for WhatsApp, Telegram, Email and SMS. API: `GET /v1/contacts/{contact_id}/consent` and `PUT /v1/contacts/{contact_id}/consent`. A grant for one channel never implies consent for another. Customer 360 exposes grant/withdraw controls. Existing installations must apply `database/consent.cql`.


## Linking and unlinking existing deals/tasks

The bulk association endpoint is:

`POST /v1/customer360/associations/bulk`

Request body:

```json
{
  "resource_type": "deals",
  "resource_ids": [
    "00000000-0000-0000-0000-000000000101",
    "00000000-0000-0000-0000-000000000102"
  ],
  "contact_id": "00000000-0000-0000-0000-000000000001"
}
```

Use `resource_type` `deals` or `tasks`, one to 100 unique resource UUIDs, and a contact UUID. Set `contact_id` to `null` to unlink the selected records. The API verifies the target contact and every record using tenant-scoped primary-key reads before writing anything. Unknown or cross-tenant IDs reject the whole request. Each record's canonical association update and corresponding old-contact delete/new-contact upsert events are appended in one logged Cassandra batch. The API then updates the materialized profile row and records linked/unlinked activity. The Deals and Tasks pages expose the same operation through checkboxes and a bulk contact selector.

### Historical activity policy

VYTRON does not synthesize historical activity from current contact/deal/task state. A backfill may rebuild current profile cards from canonical rows, but it must not claim that a present-day backfill is the time when a historical event happened, invent an actor, or create a synthetic event that looks like a real customer interaction. Historical activity may only be imported from a source that supplies the original event timestamp, event type, resource identity, and provenance; preserve the source timestamp and record the import provenance separately. Until such an importer is implemented and reviewed, existing historical activity remains unavailable rather than fabricated.
