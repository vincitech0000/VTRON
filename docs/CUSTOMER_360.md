# Customer 360

Customer 360 is a tenant-scoped contact profile that combines the canonical contact row with linked deals, tasks, inbox conversations, and an append-only activity timeline.

## API

`GET /v1/contacts/{contact_id}/360?limit=50`

- Requires the existing VYTRON bearer token.
- The contact lookup is scoped by the authenticated tenant.
- `limit` is bounded to 1–200 and applies to each related collection.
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
- Existing contacts and related records are not automatically backfilled. Existing deals are visible after they are updated or re-saved with their contact link; existing tasks need an explicit `contact_id` and an update/re-save. Existing conversations need to be linked to the contact and re-saved or re-created through the inbox API.

Cassandra does not provide a multi-table transaction for these writes. The API currently writes the canonical row and its materialized index sequentially; production hardening should move index maintenance to an idempotent outbox/Kafka consumer with reconciliation before high-volume use.

## Current scope

This release provides a read-oriented profile view and a contacts directory/profile UI at `/app/contacts` and `/app/contacts/{contact_id}`. It does not dispatch WhatsApp/Telegram messages, merge duplicate contacts, or create deals/tasks from this screen. Provider delivery remains governed by the existing inbox adapter status.
